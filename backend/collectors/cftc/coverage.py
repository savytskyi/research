"""Coverage identities and reviewed publisher withdrawals for COT archives."""

from pathlib import Path
from urllib.parse import urlparse

import pandas as pd

from backend.common.common import load_json, sha256_bytes

MARKET = "Market_and_Exchange_Names"
CODE = "CFTC_Contract_Market_Code"
FLAG = "FutOnly_or_Combined"


def contract_code(values):
    return (
        values.astype(str).str.strip().str.replace(r"\.0$", "", regex=True).str.zfill(6)
    )


def keys(frame, dates, source, default_flag="futonly"):
    """CFTC contract codes survive name corrections. ICE identifies markets by name."""
    market = frame[MARKET].astype("string").str.strip()
    if source == "CFTC":
        code = frame[CODE]
        market = ("code:" + contract_code(code)).where(code.notna(), "name:" + market)
    else:
        market = "name:" + market
    flag = (
        frame[FLAG].astype("string").str.strip().str.casefold().fillna(default_flag)
        if FLAG in frame
        else pd.Series(default_flag, index=frame.index)
    )
    if dates.isna().any() or market.isna().any():
        raise ValueError(f"{source} COT archive contains incomplete coverage keys")
    return set(zip(market, dates, flag))


def require_coverage(label, old, new, withdrawals=()):
    missing = old.difference(new, withdrawals)
    if missing:
        raise ValueError(
            f"{label}: unexplained historical coverage loss "
            f"({len(missing)} observations, examples: {sorted(missing)[:5]})"
        )


def reviewed_withdrawals(root, config, stream, archive, candidate_sha, missing):
    """Match the exact removed keys and replacement bytes to a reviewed publisher notice."""
    path = config / "cot_withdrawals.json"
    if not path.exists():
        return set()
    for review in load_json(path).get(stream, []):
        if (review["archive"], review["sha256"]) != (archive, candidate_sha):
            continue
        rows = {tuple(row) for row in review["rows"]}
        if rows != missing:
            continue
        notice = load_json(root / review["evidence_receipt"])
        host = urlparse(notice["source_url"]).hostname or ""
        domain = "ice.com" if stream == "ice" else "cftc.gov"
        if (
            urlparse(notice["source_url"]).scheme == "https"
            and (host == domain or host.endswith("." + domain))
            and sha256_bytes((root / notice["raw_path"]).read_bytes())
            == notice["raw_sha256"]
            and notice["raw_sha256"] != candidate_sha
        ):
            return rows
        raise ValueError(f"{stream}/{archive}: invalid publisher withdrawal evidence")
    return set()


def active_withdrawals(state, stream):
    path = Path(state) / f"{stream}_cot_manifest.json"
    if not path.exists():
        return set()
    manifest = load_json(path)
    if manifest.get("pending"):
        return set()
    return {tuple(row) for row in manifest.get("withdrawals", [])}


def market_dates(withdrawals, cfg, flag):
    if "contract_market_code" in cfg:
        markets = {"code:" + cfg["contract_market_code"]}
    else:
        markets = {
            "name:" + name for name in cfg.get("market_names", [cfg["market_name"]])
        }
    return {date for key, date, kind in withdrawals if key in markets and kind == flag}


def catalog_withdrawals(root, source, dataset, gone, definitions):
    """Only permit catalog withdrawals recorded in the corresponding accepted raw manifest."""
    if source == "CFTC TFF":
        rows = active_withdrawals(root / "state", dataset)
        by_code = {(key, date) for key, date, flag in rows if flag == "futonly"}
        return (
            {
                (sid, date)
                for sid, date, *_ in gone
                if (f"code:{definitions[sid].rsplit(':', 2)[-2]}", date) in by_code
            }
            if by_code
            else set()
        )
    config = root / "config" / "cftc_markets.json"
    if not config.exists():
        return set()
    cfg = load_json(config).get(dataset)
    if cfg is None:
        return set()
    rows = active_withdrawals(root / "state", source.lower())
    dates = market_dates(rows, cfg, "futonly")
    return {(sid, date) for sid, date, *_ in gone if date in dates}
