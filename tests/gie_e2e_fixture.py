"""Build a disposable frontend catalog from invented provider responses."""

from pathlib import Path
from unittest.mock import Mock
from backend.collectors.gie.adapter import entity, load
from backend.collectors.gie.client import Client
from backend.collectors.gie.sync import refresh, progress
from backend.markets.energy.store import Store
from backend.markets.energy.publish import publish
from backend.common.common import atomic_write_json


def provider_response(platform):
    row = dict(
        gasDayStart="2026-10-08",
        gasDayEnd="2026-10-09",
        status="E",
        updatedAt="2026-10-09 16:00:00",
        info=[],
    )
    if platform == "agsi":
        row.update(
            gasInStorage="40",
            workingGasVolume="80",
            full="50",
            injection="1",
            withdrawal="2",
            trend="0",
        )
    else:
        row.update(
            inventory={"lng": "12", "gwh": "120"},
            dtmi={"lng": "48", "gwh": "480"},
            sendOut="22",
            dtrs="44",
        )
    return {"data": [row], "last_page": 1, "total": 1}


def build(root):
    targets, files = {}, {}
    for platform in ("agsi", "alsi"):
        ent = entity(platform, "aggregate", "eu", "EU aggregate", {"type": "eu"})
        payload = provider_response(platform)
        day = payload["data"][0]["gasDayStart"]
        session = Mock()
        session.get.return_value = Mock(status_code=200, json=lambda: payload)
        client = Client("test-fixture-key", session, sleep=lambda _: None)
        item = refresh(root, client, ent, {}, day, window=[day, day])
        path = root / "data/clean/gie" / f"{ent['id']}.json"
        assert (
            path.read_bytes()
            == (root / "data/raw/gie" / f"{item['sha256']}.json").read_bytes()
        )
        targets[platform] = [ent]
        files[ent["id"]] = item
    state = {"status": "partial", "files": files}
    state["progress"] = progress(state, targets, day)
    atomic_write_json(state, root / "state/gie_sync.json")
    store = Store(root)
    try:
        for ent in [items[0] for items in targets.values()]:
            assert store.ingest(
                "GIE " + ent["platform"].upper(),
                ent["id"],
                load,
                root / "data/clean/gie" / f"{ent['id']}.json",
                upstream_success_at=files[ent["id"]]["last_sync"],
            )
        return publish(store)
    finally:
        store.close()


if __name__ == "__main__":
    import sys

    build(Path(sys.argv[1]))
