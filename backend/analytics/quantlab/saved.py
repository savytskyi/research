"""Private QuantLab report artifacts, with the inputs needed for replay."""

import gzip
from importlib.metadata import version
import json
from pathlib import Path
import re
import subprocess
from uuid import uuid4
import zlib

from backend.analytics.positioning_research.data import Prices
from backend.common import obs
from backend.storage.path_io import atomic_write_bytes
from backend.common.common import canonical_json_bytes, sha256_bytes, utc_now

from backend.common.paths import CHECKOUT

FORMAT_VERSION = 1
METHODOLOGY_VERSION = 13
RUN_ID = re.compile(r"[a-f0-9]{32}")
PRICE_FIELDS = ("sessions", "trade_ret", "info_ret", "price", "roll", "term", "basis")


def encode_prices(prices):
    from backend.common.common import finite_float

    from backend.markets.pricing import bar_editions

    from .dated_prices import DatedPrices

    if isinstance(prices, DatedPrices):
        return {
            **encode_prices(prices.prices),
            "held": prices.held,
            **({"verified_market": prices.market} if prices.market is not None else {}),
            "editions": bar_editions.encode(prices.versions),
            **(
                {
                    "identity_editions": [
                        [cid, [[at.isoformat(), contract] for at, contract in editions]]
                        for cid, editions in prices.identities.versions.items()
                    ]
                }
                if prices.identities is not None
                else {}
            ),
        }
    result = {
        "sessions": prices.sessions,
        "roll": prices.roll.tolist(),
        "basis": prices.basis,
    }
    for field in ("trade_ret", "info_ret", "price", "term"):
        result[field] = [finite_float(value) for value in getattr(prices, field)]
    if hasattr(prices, "non_positive"):
        result["non_positive"] = prices.non_positive
    if hasattr(prices, "lineage"):
        result["lineage"] = prices.lineage
    return result


def decode_prices(value):
    from backend.markets.pricing import bar_editions
    from backend.markets.pricing.contract_editions import ContractHistory

    from .dated_prices import DatedPrices

    prices = Prices(*(value[key] for key in PRICE_FIELDS))
    if "non_positive" in value:
        prices.non_positive = value["non_positive"]
    if "lineage" in value:
        prices.lineage = value["lineage"]
    if "editions" in value:
        from backend.markets.energy.pit import timestamp

        identities = None
        if "identity_editions" in value:
            identities = {
                cid: [(timestamp(at), contract) for at, contract in editions]
                for cid, editions in value["identity_editions"]
            }
        return DatedPrices(
            prices,
            value["held"],
            bar_editions.decode(value["editions"]),
            ContractHistory(identities) if identities is not None else None,
            market=value.get("verified_market"),
        )
    return prices


def digest(value):
    return sha256_bytes(canonical_json_bytes(value))


def code_revision():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=CHECKOUT,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def directory(root):
    return Path(root) / "reports" / "quantlab"


def save(root, parameters, inputs, result):
    run_id = uuid4().hex
    meta = {
        "id": run_id,
        "created_at": utc_now(),
        "parameters": parameters,
        "format_version": FORMAT_VERSION,
        "methodology": {
            "quantlab": METHODOLOGY_VERSION,
            "code_revision": code_revision(),
            "numpy": version("numpy"),
        },
        "inputs_sha256": digest(inputs),
        "result_sha256": digest(result),
    }
    roll_versions = {
        key: value["lineage"]["roll_method_version"]
        for key in ("prices", "other_prices")
        if "roll_method_version" in (value := inputs.get(key, {})).get("lineage", {})
    }
    if roll_versions:
        meta["methodology"]["listed_futures_roll"] = roll_versions
    payload = {"inputs": inputs, "result": result}
    # The first line is the run summary, so listing never decodes historical input rows.
    content = b"\n".join(
        (canonical_json_bytes(meta), canonical_json_bytes(payload), b"")
    )
    atomic_write_bytes(
        directory(root) / f"{run_id}.json.gz", gzip.compress(content, mtime=0)
    )
    return {**meta, "result": result}


def methodology_status(meta):
    version = meta.get("methodology", {}).get("quantlab")
    params = meta["parameters"]
    kind = params.get("study")
    if type(version) is not int or not 1 <= version <= METHODOLOGY_VERSION:
        return {
            "obsolete": True,
            "obsolete_reasons": ["Unknown QuantLab methodology version."],
        }
    if version in (1, 2) and kind in ("events", "cross"):
        return {
            "obsolete": True,
            "obsolete_reasons": [
                "Stored prices may include editions unavailable at the study cutoff."
            ],
        }
    if version == 3 and kind == "cross" and params.get("provenance") != "retrospective":
        return {
            "obsolete": True,
            "obsolete_reasons": [
                "Rolling correlations may include revisions unavailable on their observation dates."
            ],
        }
    if version in (4, 5) and kind == "cl_options":
        return {
            "obsolete": True,
            "obsolete_reasons": [
                "Capture coverage may include option runs that finished after the study cutoff."
            ],
        }
    if version in (2, 3) and kind == "cl_options":
        return {
            "obsolete": True,
            "obsolete_reasons": [
                "Forecasts may use a future opening price or omit training bars available at the decision cutoff."
            ],
        }
    if (
        version in (2, 3)
        and kind == "strategy"
        and (
            params.get("provenance", "strict") == "strict"
            or params.get("indicator", "momentum") == "momentum"
        )
    ):
        return {
            "obsolete": True,
            "obsolete_reasons": [
                "Simulated trades may use settlement editions unavailable on their execution dates."
            ],
        }
    if version in (1, 2, 3, 4, 5) and (
        kind == "strategy"
        or (kind == "conditional" and params.get("validation_mode") == "walk_forward")
    ):
        reconstructed = (
            params.get(
                "provenance",
                "reconstructed" if params.get("exploratory") == "1" else "strict",
            )
            == "reconstructed"
        )
        if reconstructed or kind == "strategy":
            reason = (
                "Reconstructed inputs may include observations unavailable on the simulated decision dates."
                if reconstructed
                else "An entry without a verified settlement may have been skipped before the first usable settlement."
            )
            return {"obsolete": True, "obsolete_reasons": [reason]}
    if version in (1, 2, 3, 4, 5) and (
        kind == "analogs"
        or (kind == "conditional" and params.get("indicator") in ("crude", "gas"))
    ):
        release_reason = "A later dated EIA edition may have displaced an earlier verified first release."
    else:
        release_reason = None
    reasons = (
        ["Curve features may have depended on the latest futures bar table."]
        if version in (1, 2, 3, 4)
        and kind == "analogs"
        and "curve" in params.get("features", "").split(",")
        else []
    )
    if release_reason:
        reasons.append(release_reason)
    if (
        isinstance(version, int)
        and version < 9
        and kind == "analogs"
        and "positioning" in params.get("features", "").split(",")
    ):
        reasons.append(
            "CFTC positioning used the first capture even after a correction was available."
        )
    if (
        isinstance(version, int)
        and version < 7
        and (
            kind == "analogs"
            or (
                kind in ("cross", "events")
                and params.get("provenance") != "retrospective"
            )
            or (
                kind in ("strategy", "conditional")
                and (
                    params.get("provenance", "strict") == "strict"
                    or params.get("indicator", "momentum") in ("momentum", "ratio")
                )
            )
        )
    ):
        reasons.append(
            "Futures contract details or roll decisions may have used later information."
        )
    if (
        isinstance(version, int)
        and 7 <= version < 10
        and (
            kind == "analogs"
            or (
                kind in ("events", "cross")
                and params.get("provenance") != "retrospective"
            )
            or (
                kind in ("conditional", "strategy")
                and (
                    params.get(
                        "provenance",
                        "reconstructed"
                        if params.get("exploratory") == "1"
                        else "strict",
                    )
                    == "strict"
                    or params.get("validation_mode") == "walk_forward"
                    or params.get("indicator", "momentum") in ("momentum", "ratio")
                )
            )
        )
    ):
        reasons.append(
            "Futures selection may have skipped a required delivery identity."
        )
    if isinstance(version, int) and version < 11 and kind == "cl_options":
        reasons.append(
            "Option and futures contract terms may include details unavailable at capture."
        )
    if (
        isinstance(version, int)
        and version < 12
        and kind == "analogs"
        and params.get("market", "NG" if params.get("indicator") == "gas" else "CL")
        == "NG"
        and "seasonal" in params.get("features", "").split(",")
    ):
        reasons.append(
            "WNGSR seasonal comparisons may have used storage levels published after the release cutoff."
        )
    if isinstance(version, int) and version < 13:
        indicator = params.get("indicator") or ""
        if kind in ("strategy", "conditional") and (
            indicator in ("real", "usd", "gas", "crude") or indicator.startswith("gfs_")
        ):
            reasons.append(
                "Signal evidence may include conflicting editions or observations beyond the study cutoff."
            )
        if (kind == "events" and params.get("provenance") != "retrospective") or (
            kind == "analogs"
            and (params.get("target_date") or params.get("indicator") == "crude")
        ):
            reasons.append(
                "Release evidence may include conflicting observations or data beyond the target date."
            )
        if kind == "analogs" and "positioning" in params.get("features", "").split(","):
            reasons.append(
                "Positioning may have been unavailable at the recorded capture."
            )
    if version != 1:
        return {"obsolete": True, "obsolete_reasons": reasons} if reasons else {}

    strict = (
        params.get(
            "provenance",
            "reconstructed" if params.get("exploratory") == "1" else "strict",
        )
        == "strict"
    )
    if kind == "analogs" or (kind in ("conditional", "strategy") and strict):
        reasons.append(
            "Price marks or revisions may have been unavailable at the research cutoff."
        )
    if kind in ("conditional", "strategy") and params.get("indicator", "momentum") in (
        "momentum",
        "ratio",
    ):
        reasons.append(
            "Price-derived signals may include operands published after their signal date."
        )
    if params.get("validation_mode") == "walk_forward":
        reasons.append(
            "Training may include returns published after the decision date."
        )
    if kind == "cl_options":
        reasons.append(
            "Bar refetches or revisions may affect price and training eligibility."
        )
    return {"obsolete": True, "obsolete_reasons": reasons} if reasons else {}


def read_metadata(handle, run_id):
    meta = json.loads(handle.readline().decode("utf-8"))
    if (
        not isinstance(meta, dict)
        or meta.get("format_version") != FORMAT_VERSION
        or meta.get("id") != run_id
        or not isinstance(meta.get("parameters"), dict)
        or not isinstance(meta.get("methodology", {}), dict)
        or not isinstance(meta["parameters"].get("features", ""), str)
    ):
        raise ValueError("Unsupported saved study format")
    return meta


def read_summary(path, run_id):
    with gzip.open(path, "rb") as handle:
        meta = read_metadata(handle, run_id)
        # Reach the gzip footer to detect truncation or CRC errors even when the
        # summary line is intact. Only explicit loads decode and hash the payload.
        while handle.read(64 * 1024):
            pass
    if not isinstance(meta["parameters"].get("study"), str):
        raise ValueError("Missing saved study type")
    canonical_json_bytes(meta)
    return {**meta, **methodology_status(meta)}


def report_unreadable(run_id, error):
    obs.event(
        "quantlab.saved.summary_unreadable",
        level="warning",
        study_id=run_id,
        error_type=type(error).__name__,
        detail=str(error),
    )


def summary_entries(root):
    paths = []
    for path in directory(root).glob("*.json.gz"):
        run_id = path.name.removesuffix(".json.gz")
        if not RUN_ID.fullmatch(run_id):
            continue
        try:
            modified = path.stat().st_mtime_ns
        except OSError as error:
            report_unreadable(run_id, error)
            # Its position is unknown, so consider it before ordered candidates.
            yield run_id, None
        else:
            paths.append((modified, run_id, path))
    for _, run_id, path in sorted(paths, reverse=True):
        try:
            summary = read_summary(path, run_id)
        except (OSError, EOFError, zlib.error, ValueError, RecursionError) as error:
            report_unreadable(run_id, error)
            summary = None
        yield run_id, summary


def summaries(root):
    for _, summary in summary_entries(root):
        if summary is not None:
            yield summary


def latest_id(root, study):
    for run_id, summary in summary_entries(root):
        if summary is None:
            raise ValueError(
                f"Cannot determine the latest {study} study: saved study {run_id} is unreadable"
            )
        if summary["parameters"]["study"] == study:
            return run_id
    return None


def list_runs(root):
    from itertools import islice

    return {"runs": list(islice(summaries(root), 100))}


def load(root, run_id):
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid saved study ID")
    with gzip.open(directory(root) / f"{run_id}.json.gz", "rb") as handle:
        meta = read_metadata(handle, run_id)
        payload = json.loads(handle.readline().decode("utf-8"))
        if handle.read(1):
            raise ValueError("Unexpected data after saved study payload")
    if any(
        digest(payload[key]) != meta[f"{key}_sha256"] for key in ("inputs", "result")
    ):
        raise ValueError("Saved study checksum mismatch")
    return {**meta, **methodology_status(meta), **payload}
