"""Check committed annual artifact against its successful collector manifest."""

from pathlib import Path
import hashlib
import json
from backend.common.common import ROOT
from backend.collectors.energy_institute.sync import (
    CLEAN,
    PRIMARY_CLEAN,
    TRADE_CLEAN,
    PARSER_VERSION,
)


def validate(root=ROOT, *, primary=False):
    root = Path(root)
    state = json.loads(
        (
            root
            / (
                "state/energy_institute_primary_2024.json"
                if primary
                else "state/energy_institute.json"
            )
        ).read_text()
    )
    content = (root / (PRIMARY_CLEAN if primary else CLEAN)).read_bytes()
    if (
        state["parser_version"] != PARSER_VERSION
        or hashlib.sha256(content).hexdigest() != state["clean_sha256"]
    ):
        raise ValueError("EI annual snapshot checksum/version mismatch")
    payload = json.loads(content)
    raw = (
        root / "data/raw/energy_institute" / f"{state['raw_sha256']}.xlsx"
    ).read_bytes()
    if (
        hashlib.sha256(raw).hexdigest() != state["raw_sha256"]
        or payload.get("raw_sha256") != state["raw_sha256"]
    ):
        raise ValueError("EI raw workbook checksum mismatch")
    if not payload.get("series") or payload.get("source_url") != state["url"]:
        raise ValueError("EI empty snapshot or provenance mismatch")
    from backend.collectors.energy_institute.adapter import load

    list(load(content))
    if not primary and state.get("trade_sha256"):
        from backend.collectors.energy_institute.oil_trade import check

        trade = (root / TRADE_CLEAN).read_bytes()
        if hashlib.sha256(trade).hexdigest() != state["trade_sha256"]:
            raise ValueError("EI oil trade snapshot checksum mismatch")
        trade = check(trade)
        if trade.get("raw_sha256") != state["raw_sha256"] or trade.get(
            "edition"
        ) != payload.get("edition"):
            raise ValueError(
                "EI oil trade snapshot is not from the current annual workbook"
            )
    if primary and not payload.get("historical_primary"):
        raise ValueError(
            "Historical artifact lacks its separate primary energy definition"
        )
    return True


if __name__ == "__main__":
    validate()
    if (ROOT / PRIMARY_CLEAN).exists():
        validate(primary=True)
    print("Energy Institute annual snapshot verified")
