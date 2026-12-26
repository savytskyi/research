"""Validate snapshot checksums, product boundaries, periods and conversions."""

import json
import math
from pathlib import Path
import re
import sys
from backend.common.paths import ROOT
from backend.collectors.official_production.io import sha, read_bytes, read_text
from backend.collectors.official_production.parsers import rate

SOURCES = {
    "statcan": ("Statistics Canada", "CA"),
    "anp": ("ANP", "BR"),
    "sodir": ("SODIR", "NO"),
    "cer": ("CER", "CA"),
    "desnz": ("DESNZ", "GB"),
    "desnz_exports": ("DESNZ", "GB"),
    "nsta": ("NSTA", "GB"),
}


def validate_payload(data):
    if data.get("schema_version") != 1 or not data.get("series"):
        raise ValueError("Empty/invalid official snapshot")
    identities = set()
    for s in data["series"]:
        sid = s["source_series_id"]
        if (
            sid in identities
            or s["source"] != data["source"]
            or (s["source"], s["country"]) not in SOURCES.values()
        ):
            raise ValueError("Invalid/duplicate series identity")
        identities.add(sid)
        if (
            s["unit"] not in ("kb/d", "kt")
            or s["product"]
            not in ("crude", "condensate", "ngl", "total_oil", "crude_and_condensate")
            or s["metric"] not in ("production", "exports")
            or not s["definition"]
            or not s["points"]
        ):
            raise ValueError("Invalid series definition")
        previous = ""
        for p in s["points"]:
            month = p["period"]
            if (
                not re.fullmatch(r"\d{4}-\d{2}", month)
                or not 1900 <= int(month[:4]) <= 2200
                or not 1 <= int(month[5:]) <= 12
                or month <= previous
            ):
                raise ValueError("Invalid/duplicate/unsorted month")
            previous = month
            if type(p["contributors"]) is not int or p["contributors"] <= 0:
                raise ValueError("Invalid contributor count")
            for key in ("value", "original_value"):
                v = p[key]
                if v is not None and (
                    isinstance(v, bool)
                    or not isinstance(v, (float, int))
                    or not math.isfinite(v)
                    or (v < 0 and data["source"] != "SODIR")
                ):
                    raise ValueError("Invalid native/converted value")
            raw = p["original_value"]
            unit = p["original_unit"]
            if unit == "kt/month" and s["unit"] == "kt":
                expected = raw
            elif unit == "bbl/day" and s["unit"] == "kb/d":
                expected = None if raw is None else raw / 1000
            elif s["unit"] == "kb/d" and unit in (
                "m3/month",
                "million Sm3/month",
                "bbl/month",
            ):
                factor = {
                    "m3/month": 6.289810770432105,
                    "million Sm3/month": 6.289810770432105e6,
                    "bbl/month": 1,
                }[unit]
                expected = rate(raw, month, factor)
            else:
                raise ValueError("Unexpected unit/conversion boundary")
            if (expected is None) != (p["value"] is None) or (
                expected is not None
                and not math.isclose(expected, p["value"], rel_tol=1e-10, abs_tol=1e-8)
            ):
                raise ValueError("Native value does not match converted value")


def read_snapshot(root, name, item):
    root = Path(root)
    content = read_bytes(root / f"data/clean/official_production/{name}.json")
    if sha(content) != item.get("clean_sha256"):
        raise ValueError(f"{name}: clean checksum mismatch")
    data = json.loads(content)
    if (data.get("source"), data.get("raw_sha256")) != (
        SOURCES[name][0],
        item.get("raw_sha256"),
    ):
        raise ValueError(f"{name}: manifest identity mismatch")
    validate_payload(data)
    return data


def validate(root=ROOT, *, required_sources=None):
    root = Path(root)
    state = json.loads(read_text(root / "state/official_production.json"))
    required = set(SOURCES if required_sources is None else required_sources)
    failures = sorted(required - set(state["files"]))
    for name, item in state["files"].items():
        if name not in SOURCES:
            raise ValueError("Unknown official source")
        if item.get("status") != "ok":
            failures.append(name)
        if not item.get("clean_sha256"):
            failures.append(name)
            continue
        data = read_snapshot(root, name, item)
        raw = read_bytes(
            root / f"data/raw/official_production/{name}/{data['raw_sha256']}.bin"
        )
        if sha(raw) != data["raw_sha256"]:
            raise ValueError(f"{name}: raw checksum mismatch")
        archive = (
            root
            / f"data/clean/official_production/revisions/{name}/{item['clean_sha256']}.json"
        )
        if sha(read_bytes(archive)) != item["clean_sha256"]:
            raise ValueError(f"{name}: revision checksum mismatch")
    return sorted(set(failures))


if __name__ == "__main__":
    failed = validate()
    print("Official production validation:", failed or "OK")
    sys.exit(bool(failed))
