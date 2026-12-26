"""Cached research results and the instrument list behind the Signal Research page."""

import csv
import gzip
import io
import json
from pathlib import Path

import backend.storage as storage
from backend.common.common import (
    canonical_json_bytes,
    load_json,
    sha256_bytes,
    utc_now,
)
from backend.common.paths import CHECKOUT
from backend.markets.crypto import store as crypto_store
from backend.markets.crypto.model import EXCHANGES
from backend.storage.path_io import atomic_write_bytes

from .. import saved
from ..futures_roll import DELIVERY_MONTHS
from . import engine, research, sources
from .timeline import HOUR, iso, nanoseconds

FOLDER = "research"
SHOWN = 500
RETAINED = 100
RETAINED_BYTES = 256 * 1024 * 1024
MIN_DAILY_BARS = 60
MIN_MINUTES = 10_080
KINDS = dict(etf="ETFs", stock="Stocks", index="Equity indexes")


def cutoff(raw):
    """The last full hour, unless the request names one, so repeated requests share a result."""
    if not isinstance(raw, dict) or raw.get("as_of"):
        return raw
    return dict(raw, as_of=iso(nanoseconds(utc_now()) // HOUR * HOUR))


def result_key(registry, config, specs):
    """Everything that can change a result besides later revisions of the stored data."""
    # An installation without Git has no revision, so the source itself is part of the key.
    sources_used = [("core", __file__), *specs]
    code = [
        [
            owner,
            [
                sha256_bytes(file.read_bytes())
                for file in sorted(Path(path).parent.rglob("*.py"))
            ],
        ]
        for owner, path in sources_used
    ]
    versions = [research.VERSION, engine.VERSION, saved.code_revision()]
    versions.append(registry.signals[config["signal"]].version)
    return saved.digest([config, versions, code])


def run(registry, history, raw, *, specs=(), progress=lambda *_: None, fresh=False):
    """A result from the cache, or a new one with its occurrences as a CSV file."""
    config = research.resolve(registry, history, raw)
    folder = Path(history.cache) / FOLDER
    key = result_key(registry, config, specs)
    path = folder / f"{key}.json.gz"
    if not fresh:
        try:
            result = json.loads(gzip.decompress(path.read_bytes()))
            path.touch()
            return dict(result, cached=True)
        except (OSError, EOFError, ValueError):
            pass
    result = research.run(registry, history, raw, progress)
    table = occurrences_csv(result)
    for analysis in result["analyses"]:
        if "occurrences" in analysis:
            analysis["occurrences"] = latest(analysis["occurrences"], SHOWN)
    result.update(key=key, created_at=utc_now(), code_revision=saved.code_revision())
    atomic_write_bytes(folder / f"{key}.csv.gz", gzip.compress(table, 5, mtime=0))
    atomic_write_bytes(path, gzip.compress(canonical_json_bytes(result), 5, mtime=0))
    prune(folder)
    return dict(result, cached=False)


def latest(table, count):
    """The newest rows of an occurrence table, newest first."""

    def cut(columns):
        return {name: values[-count:][::-1] for name, values in columns.items()}

    horizons = {name: cut(columns) for name, columns in table["horizons"].items()}
    return dict(table, columns=cut(table["columns"]), horizons=horizons)


def occurrences_csv(result):
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    horizons = list(
        dict.fromkeys(
            name
            for analysis in result["analyses"]
            for name in analysis.get("occurrences", {}).get("horizons", ())
        )
    )
    base = "evaluated event_time value reference_price entry_time entry_price".split()
    parts = ("outcome", "reason", "favorable", "adverse")
    writer.writerow(
        ["instrument", "signal", "timeframe", *base]
        + [f"{name} {part}" for name in horizons for part in parts]
    )
    for analysis in result["analyses"]:
        table = analysis.get("occurrences")
        if not table:
            continue
        rows = len(table["columns"]["evaluated"])
        empty = [None] * rows
        columns = [table["columns"][name] for name in base] + [
            table["horizons"].get(name, {}).get(part, empty)
            for name in horizons
            for part in parts
        ]
        head = [analysis["instrument"], result["signal"]["id"], analysis["timeframe"]]
        writer.writerows(head + list(row) for row in zip(*columns))
    return text.getvalue().encode()


def prune(folder):
    """Drop the least recently used results beyond the retained count and size."""
    held, size = 0, 0
    files = [(path, path.stat()) for path in folder.glob("*.json.gz")]
    for path, info in sorted(files, key=lambda item: -item[1].st_mtime):
        table = path.with_name(path.name.replace(".json.gz", ".csv.gz"))
        held += 1
        size += info.st_size + (table.stat().st_size if table.exists() else 0)
        if held > 1 and (held > RETAINED or size > RETAINED_BYTES):
            path.unlink(missing_ok=True)
            table.unlink(missing_ok=True)


def _rows(root, name, sql, params=()):
    db = storage.for_root(root).database(name)
    if not db.path.exists():
        return []
    with db.read() as con:
        return con.execute(sql, list(params)).fetchall()


def _crypto(root):
    for exchange in EXCHANGES:
        with crypto_store.existing(storage.for_root(root).database_for(exchange)) as con:  # fmt: skip
            if con is None:
                continue
            rows = con.execute(
                """SELECT instrument, records, first_ms, last_ms FROM crypto_stream_counts
                WHERE feed='bars' AND records>=? ORDER BY records DESC""",
                [MIN_MINUTES],
            ).fetchall()
        for name, _, first, last in rows:
            _, market, symbol = name.split(":", 2)
            yield dict(
                id=name,
                symbol=symbol,
                name=f"{symbol} · {exchange.title()} {market}",
                asset_class="Crypto",
                first=iso(first * sources.MS)[:10],
                last=iso(last * sources.MS)[:10],
            )


def instruments(root):
    """Instruments with enough stored prices to research, by asset class."""
    aliases = {value: key for key, value in sources.ALIASES.items()}
    found = []
    specs = load_json(CHECKOUT / "backend/markets/instrument_specs.json")["futures"]
    for product, first, last in _rows(
        root,
        "ibkr",
        """SELECT product, min(session_date)::VARCHAR, max(session_date)::VARCHAR
        FROM futures_daily_bars WHERE what_to_show='TRADES' GROUP BY 1
        HAVING count(DISTINCT session_date)>=? ORDER BY 1""",
        [MIN_DAILY_BARS],
    ):
        if product in DELIVERY_MONTHS:
            found.append(
                dict(
                    id=f"futures:{product}",
                    symbol=product,
                    name=specs.get(product, {}).get("name", product),
                    asset_class="Commodity futures",
                    first=first,
                    last=last,
                )
            )
    try:
        sources.host_config(root)
    except (sources.NotConfigured, sources.CatalogError, OSError):
        pass
    else:
        found.append(
            dict(
                id=sources.ALIASES["ES"],
                symbol="ES",
                name="E-mini S&P 500 · Depth Archive recordings",
                asset_class="Index futures",
            )
        )
    found.extend(_crypto(root))
    for listing, symbol, name, kind, first, last in _rows(
        root,
        "equities",
        """SELECT i.id, i.symbol, i.name, i.kind, min(session_date)::VARCHAR, max(session_date)::VARCHAR
        FROM equity_latest_bars b JOIN equity_instruments i ON i.id=b.instrument_id
        WHERE interval='1d' AND origin='historical' AND basis IN ('split_adjusted', 'index_level')
          AND timezone IN ('America/New_York', 'America/Chicago')
        GROUP BY ALL HAVING count(DISTINCT session_date)>=? ORDER BY 2""",
        [MIN_DAILY_BARS],
    ):
        found.append(
            dict(
                id=f"equity:{listing}",
                symbol=symbol,
                name=name,
                asset_class=KINDS.get(kind, "Equities"),
                first=first,
                last=last,
            )
        )
    for row in found:
        row["alias"] = aliases.get(row["id"])
        row["timeframes"] = list(sources.NATIVE[sources.source_of(row["id"])])
    return found
