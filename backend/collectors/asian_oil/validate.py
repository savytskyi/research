"""Validate complete committed snapshots and their raw/document checksums."""

from datetime import date
import calendar
import json
import math
import re
from pathlib import Path
import sys
from urllib.parse import urlparse
from backend.collectors.official_production.io import read_bytes, read_text
from backend.common.paths import ROOT
from backend.collectors.asian_oil.evidence import sha, row_key, locked
from backend.collectors.asian_oil.sources import SOURCES


def validate_payload(payload):
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("records"), list)
        or not payload["records"]
    ):
        raise ValueError("Empty/unknown Asian snapshot")
    keys = set()
    for row in payload["records"]:
        required = (
            "source",
            "country",
            "product",
            "metric",
            "scope",
            "unit",
            "value",
            "original_value",
            "original_unit",
            "period",
            "period_start",
            "period_end",
            "definition",
            "source_url",
            "raw_sha256",
        )
        if not isinstance(row, dict) or any(k not in row for k in required):
            raise ValueError("Incomplete petroleum observation")
        if any(
            not isinstance(row[k], str) or not row[k]
            for k in required
            if k not in ("value", "original_value")
        ):
            raise ValueError("Invalid observation metadata")
        if row["source"] != payload["source"] or row["source"] not in (
            "PPAC",
            "METI",
            "NBS",
            "PAJ",
            "KNOC",
        ):
            raise ValueError("Wrong source")
        if (
            row["country"]
            != {"PPAC": "IN", "METI": "JP", "NBS": "CN", "PAJ": "JP", "KNOC": "KR"}[
                row["source"]
            ]
        ):
            raise ValueError("Wrong country")
        if row["metric"] not in (
            "production",
            "throughput",
            "imports",
            "exports",
            "consumption",
            "stocks",
            "utilization",
        ):
            raise ValueError("Unexpected flow")
        if row["unit"] not in ("kt", "Mt", "m3 oil", "%", "kb"):
            raise ValueError("Unexpected native unit")
        if (row["metric"] == "utilization") != (row["unit"] == "%"):
            raise ValueError("Utilization must use percentage units")
        for field in ("value", "original_value"):
            if row[field] is not None and (
                isinstance(row[field], bool)
                or not isinstance(row[field], (int, float))
                or not math.isfinite(row[field])
                or row[field] < 0
            ):
                raise ValueError("Invalid quantity")
        units = {
            "PPAC": {
                "MMT": ("kt", 1000),
                "TMT": ("kt", 1),
                "Thousand Metric Tonnes": ("kt", 1),
            },
            "METI": {"kl": ("m3 oil", 1)},
            "NBS": {"million tons": ("Mt", 1)},
            "PAJ": {"kl": ("m3 oil", 1), "%": ("%", 1)},
            "KNOC": {"천Bbl": ("kb", 1)},
        }
        expected = units[row["source"]].get(row["original_unit"])
        if not expected or expected[0] != row["unit"]:
            raise ValueError("Original unit/definition mismatch")
        if (row["value"] is None) != (row["original_value"] is None):
            raise ValueError("Missing original quantity")
        if row["value"] is not None and not math.isclose(
            row["value"],
            row["original_value"] * expected[1],
            rel_tol=1e-10,
            abs_tol=1e-6,
        ):
            raise ValueError("Original quantity conversion mismatch")
        start, end = (
            date.fromisoformat(row["period_start"]),
            date.fromisoformat(row["period_end"]),
        )
        if start > end or end > date.today():
            raise ValueError("Invalid period")
        kind = row.get("period_kind", "month")
        expected_frequency = {"PAJ": "weekly", "KNOC": "annual"}.get(
            row["source"], "monthly"
        )
        if row.get("frequency", "monthly") != expected_frequency:
            raise ValueError("Source/native frequency mismatch")
        if (
            row["source"] == "PAJ"
            and kind != "week"
            or row["source"] == "KNOC"
            and kind != "year"
        ):
            raise ValueError("Source/native interval mismatch")
        if kind == "week":
            if (
                row["source"] != "PAJ"
                or row.get("frequency") != "weekly"
                or row["period"] != end.isoformat()
                or (end - start).days != 6
                or end.weekday() != 5
            ):
                raise ValueError("Invalid weekly interval")
        elif kind == "year":
            if (
                row["source"] != "KNOC"
                or row.get("frequency") != "annual"
                or row["period"] != str(end.year)
                or start != date(end.year, 1, 1)
                or end != date(end.year, 12, 31)
            ):
                raise ValueError("Invalid annual interval")
        elif (
            start.day != 1
            or end.day != calendar.monthrange(end.year, end.month)[1]
            or end.strftime("%Y-%m") != row["period"]
        ):
            raise ValueError("Incomplete calendar interval")
        if (
            row.get("period_kind", "month") == "month"
            and start.strftime("%Y-%m") != row["period"]
        ):
            raise ValueError("Cumulative value labeled monthly")
        if row.get("period_kind", "month") not in (
            "month",
            "jan_feb_combined",
            "week",
            "year",
        ):
            raise ValueError("Unsupported observation interval")
        if row.get("period_kind") == "jan_feb_combined" and (
            row["source"] != "NBS" or start != date(end.year, 1, 1) or end.month != 2
        ):
            raise ValueError("Invalid combined interval")
        if (
            not row.get("definition")
            or not row.get("source_url")
            or not re.fullmatch("[a-f0-9]{64}", row.get("raw_sha256", ""))
        ):
            raise ValueError("Missing source lineage")
        url = urlparse(row["source_url"])
        if (
            url.scheme != "https"
            or url.hostname
            != {
                "PPAC": "ppac.gov.in",
                "METI": "www.e-stat.go.jp",
                "NBS": "www.stats.gov.cn",
                "PAJ": "stats.paj.gr.jp",
                "KNOC": "www.data.go.kr",
            }[row["source"]]
            or url.username
            or url.password
        ):
            raise ValueError("Unexpected source URL")
        key = row_key(row)
        if key in keys:
            raise ValueError("Duplicate petroleum observation")
        keys.add(key)
    return True


def validate(root=ROOT):
    # Read one committed generation even when a scheduled collector is running.
    with locked(root):
        return _validate(root)


def _validate(root):
    root = Path(root)
    state = json.loads(read_text(root / "state/asian_oil.json"))
    errors = []
    for name, item in state.get("sources", {}).items():
        if not SOURCES[name]["enabled"] or not item.get("clean_sha256"):
            continue
        try:
            b = read_bytes(root / f"data/clean/asian_oil/{name}.json")
            if sha(b) != item["clean_sha256"]:
                raise ValueError("Source checksum mismatch")
            validate_payload(json.loads(b))
            for doc in item.get("documents", {}).values():
                if not doc.get("clean_sha256"):
                    continue
                clean = read_bytes(
                    root / f"data/clean/asian_oil/documents/{doc['clean_sha256']}.json"
                )
                raw = read_bytes(root / f"data/raw/asian_oil/{doc['raw_sha256']}.bin")
                if sha(clean) != doc["clean_sha256"] or sha(raw) != doc["raw_sha256"]:
                    raise ValueError("Document/raw checksum mismatch")
                parsed = json.loads(clean)
                validate_payload(parsed)
                for row in parsed["records"]:
                    digest = row.get("extraction_evidence_sha256")
                    if digest:
                        if not re.fullmatch("[a-f0-9]{64}", digest):
                            raise ValueError("Invalid OCR evidence digest")
                        evidence = read_bytes(
                            root / f"data/raw/asian_oil/ocr/{digest}.json"
                        )
                        if sha(evidence) != digest:
                            raise ValueError("OCR evidence checksum mismatch")
                        checks = json.loads(evidence)["validation"]
                        if (
                            checks["period"] != row["period"]
                            or checks["original_unit"] != row["original_unit"]
                        ):
                            raise ValueError("OCR evidence interval/unit mismatch")
                    definition = row.get("definition_evidence")
                    if definition:
                        digest = definition["raw_sha256"]
                        if (
                            not re.fullmatch("[a-f0-9]{64}", digest)
                            or sha(
                                read_bytes(root / f"data/raw/asian_oil/{digest}.bin")
                            )
                            != digest
                        ):
                            raise ValueError("Definition evidence checksum mismatch")
        except Exception as error:
            errors.append(f"{name}: {error}")
    return errors


if __name__ == "__main__":
    errors = validate()
    for error in errors:
        print(error, file=sys.stderr)
    print("Asian oil validation:", "ok" if not errors else "failed")
    raise SystemExit(bool(errors))
