"""Bounded public archive reads for historical spot candles and Binance metrics."""

from bisect import bisect_right
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import os
import re
import tempfile
from zipfile import ZipFile
from io import RawIOBase


from .http import Throttled

from backend.common.data_providers import collection_url

VISION = "https://data.binance.vision/data"
KRAKEN_CDN = "https://assets.kraken.com/marketing/institutions"
BLOCK = 2 * 1024 * 1024
MAX_MEMBER = 512 * 1024 * 1024


def get(session, url, **kwargs):
    response = session.get(collection_url(url), timeout=(8, 25), **kwargs)
    if response.status_code in (418, 429):
        response.close()
        raise Throttled(
            f"{url}: HTTP {response.status_code}", response.headers.get("Retry-After")
        )
    return response


@contextmanager
def binance_metrics(session, symbol, day, staging_dir):
    name = f"{symbol}-metrics-{day}.zip"
    url = f"{VISION}/futures/um/daily/metrics/{symbol}/{name}"
    with get(session, url + ".CHECKSUM") as response:
        if response.status_code == 404:
            yield None
            return
        response.raise_for_status()
        fields = response.text.split()
        digest = fields[0].lower() if fields else ""
        if len(digest) != 64 or any(
            letter not in "0123456789abcdef" for letter in digest
        ):
            raise ValueError(f"Invalid checksum for {name}")
    with tempfile.TemporaryDirectory(dir=staging_dir) as folder:
        path = Path(folder) / name
        with get(session, url, stream=True) as response, path.open("wb") as target:
            response.raise_for_status()
            count = 0
            for block in response.iter_content(64 * 1024):
                count += len(block)
                if count > 4 * BLOCK:
                    raise ValueError(f"Oversized Binance metrics object {name}")
                target.write(block)
        yield path, digest


class RangeZip(RawIOBase):
    """Expose public ZIP parts as one seekable stream. Cache only the verified ranges used."""

    def __init__(self, session, urls, cache):
        super().__init__()
        self.session = session
        self.cache = cache
        self.parts = []
        self.starts = []
        self.length = self.position = 0
        self.block = None
        for url in urls:
            with get(
                session, url, headers={"Range": "bytes=0-0"}, stream=True
            ) as response:
                response.raise_for_status()
                if response.status_code != 206 or not response.headers.get("ETag"):
                    raise ValueError(f"{url}: conditional range access unavailable")
                match = re.fullmatch(
                    r"bytes 0-0/([1-9][0-9]*)",
                    response.headers.get("Content-Range", ""),
                )
                if not match:
                    raise ValueError(f"{url}: invalid archive range")
                total = int(match[1])
                self.starts.append(self.length)
                self.parts.append((url, total, response.headers["ETag"]))
                self.length += total
        self.key = sha256(repr(self.parts).encode()).hexdigest()

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = [0, self.position, self.length][whence] + offset
        if self.position < 0:
            raise OSError("Invalid ZIP seek")
        return self.position

    def prefetch(self, first, last, budget=12):
        """Stage a finite number of compressed blocks before allowing member extraction."""
        downloaded = 0
        while first < min(last, self.length):
            part = bisect_right(self.starts, first) - 1
            base = self.starts[part]
            size = self.parts[part][1]
            offset = ((first - base) // BLOCK) * BLOCK
            path = self.cache / f"{self.key}.{part}.{offset}"
            if not path.exists() or path.stat().st_size != min(BLOCK, size - offset):
                if downloaded >= budget:
                    return False
                self.seek(base + offset)
                self.read(1)
                downloaded += 1
            first = base + min(offset + BLOCK, size)
        return True

    def read(self, length=-1):
        need = self.length - self.position
        if length >= 0:
            need = min(need, length)
        if need > 16 * BLOCK:
            raise ValueError("Unbounded ZIP read")
        result = bytearray()
        while len(result) < need:
            part = bisect_right(self.starts, self.position) - 1
            url, total, etag = self.parts[part]
            start = self.starts[part]
            offset = self.position - start
            first = (offset // BLOCK) * BLOCK
            last = min(total, first + BLOCK) - 1
            key = (part, first)
            if self.block is None or self.block[0] != key:
                path = self.cache / f"{self.key}.{part}.{first}"
                if path.exists() and path.stat().st_size == last - first + 1:
                    data = path.read_bytes()
                else:
                    with get(
                        self.session,
                        url,
                        headers={
                            "Range": f"bytes={first}-{last}",
                            "If-Match": etag,
                        },
                        stream=True,
                    ) as response:
                        expected = f"bytes {first}-{last}/{total}"
                        if (
                            response.status_code != 206
                            or response.headers.get("Content-Range") != expected
                            or response.headers.get("ETag") != etag
                        ):
                            raise ValueError(
                                f"{url}: archive changed or returned an invalid range"
                            )
                        data = response.raw.read(last - first + 2)
                    if len(data) != last - first + 1:
                        raise ValueError(f"{url}: short archive range")
                    stage = path.with_suffix(".partial")
                    stage.write_bytes(data)
                    stage.replace(path)
                self.block = (key, data)
            data = self.block[1]
            take = data[offset - first : offset - first + need - len(result)]
            result.extend(take)
            self.position += len(take)
        return bytes(result)


class MissingArchiveMember(ValueError):
    pass


def kraken_member(session, edition, symbol, cache):
    """Stage only the matching CSV, after the publisher ZIP decoder verifies its CRC."""
    urls = (
        [f"{KRAKEN_CDN}/Kraken_OHLCVT_Full.zip.part{part:02}" for part in range(5)]
        if edition == "Full"
        else [f"{KRAKEN_CDN}/Kraken_OHLCVT_{edition}.zip"]
    )
    symbol = {"XXBTZUSD": "XBTUSD", "XETHZUSD": "ETHUSD"}.get(symbol, symbol)
    if not symbol.isascii() or not symbol.isalnum():
        raise ValueError(f"Unsupported Kraken archive symbol {symbol}")
    name = f"{symbol}_1.csv"
    cached = cache / f"Kraken_OHLCVT_{edition}-{name}"
    if cached.is_file():
        return cached
    with RangeZip(session, urls, cache) as remote, ZipFile(remote) as archive:
        members = [
            entry for entry in archive.infolist() if Path(entry.filename).name == name
        ]
        if not members:
            raise MissingArchiveMember(
                f"No one-minute member for {symbol} in {edition}"
            )
        if len(members) != 1 or members[0].file_size > MAX_MEMBER:
            raise ValueError(
                f"Expected one bounded one-minute member for {symbol} in {edition}"
            )
        member = members[0]
        if not remote.prefetch(
            member.header_offset, member.header_offset + member.compress_size + 131104
        ):
            return None
        partial = cached.with_suffix(".partial")
        with archive.open(member) as source, partial.open("wb") as target:
            while block := source.read(BLOCK):
                target.write(block)
            target.flush()
            os.fsync(target.fileno())
        partial.replace(cached)
    return cached
