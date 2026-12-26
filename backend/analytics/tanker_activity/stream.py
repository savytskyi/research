"""Continuous server-side AISStream ingestion. Separate from bounded sync_all.

Requires the optional ais-stream extra. Rights gate is checked before connecting.
Run under a service manager; evidence committed to the storage layer (physical database, one short transaction per
message, no connection held between messages) is processed by sync_all.
"""

import asyncio
import argparse
import json
import os
from pathlib import Path
import random

from backend.analytics.tanker_activity.core import (
    database,
    load_config,
    permission,
    store,
    utcnow,
)
from backend.common.quota import (
    Quota,
    QuotaExhausted,
    SyncStateCorrupt,
    connection_slot,
)
from backend.common.paths import ROOT

from backend.common.data_providers import enabled, require

# AISStream: at most 3 subscribed connections per account and per IP, at most one
# subscription message per second, at most 200 MMSIs per subscription. Not a request quota.
MAX_CONNECTIONS = 3
MAX_MMSIS = 200
SUBSCRIPTION_INTERVAL = 1.0


def subscription_message(key, config):
    message = {
        "APIKey": key,
        "BoundingBoxes": [r["bounding_box"] for r in config["regions"]],
        "FilterMessageTypes": [
            "PositionReport",
            "ShipStaticData",
            "StandardClassBPositionReport",
            "ExtendedClassBPositionReport",
        ],
    }
    mmsis = [str(m) for m in config.get("mmsi_filter", [])]
    if len(mmsis) > MAX_MMSIS:
        raise ValueError(
            f"AISStream allows at most {MAX_MMSIS} MMSIs per subscription ({len(mmsis)} configured)"
        )
    if mmsis:
        message["FiltersShipMMSI"] = mmsis
    return message


def reception(db, state, detail=""):
    with db.write() as con:
        con.execute(
            'INSERT INTO reception("at",state,detail) VALUES (?,?,?)',
            [utcnow(), state, detail],
        )


async def run(config_path=None, database_path=None):
    require("aisstream")
    config = load_config(ROOT, config_path)
    rights = permission(config, "aisstream")
    # Same ignored .env convention as the existing GFW collector. Never log keys.
    from backend.common.app_settings import load_environment

    load_environment(ROOT)
    key = os.environ.get("AISSTREAM_API_KEY", "").strip()
    if not key:
        raise ValueError("AISSTREAM_API_KEY missing")
    from websockets.asyncio.client import connect

    subscription = subscription_message(key, config)
    limit = min(
        MAX_CONNECTIONS,
        int(os.environ.get("AISSTREAM_MAX_CONNECTIONS", MAX_CONNECTIONS)),
    )
    try:
        # One slot per process; a 4th stream on this host exits instead of being refused/banned upstream.
        with connection_slot(ROOT, "aisstream", limit):
            await stream(connect, subscription, rights, database_path)
    except QuotaExhausted as exc:
        raise SystemExit(f"AISStream not started: {exc}") from None


async def stream(connect, subscription, rights, database_path=None):
    """Receive AIS messages until cancelled, reconnecting with backoff; ``rights`` is stored with every message."""
    db = database(
        database_path or ROOT
    )  # a root, or the legacy evidence.sqlite path under one
    # Persisted pacing: subscription messages from any local stream process stay >= 1 s apart.
    pacing = Quota(ROOT, "aisstream", min_interval=SUBSCRIPTION_INTERVAL)
    delay = 1
    while enabled("aisstream"):
        try:
            reception(db, "connecting")
            async with connect(
                "wss://stream.aisstream.io/v0/stream",
                compression="deflate",
                ping_interval=20,
                ping_timeout=20,
                max_queue=128,
                open_timeout=20,
            ) as ws:
                await asyncio.to_thread(pacing.acquire)
                await ws.send(json.dumps(subscription))
                reception(
                    db, "connected", "Socket connected; delivery completeness unknown"
                )
                async for frame in ws:
                    if not enabled("aisstream"):
                        return
                    at = utcnow()
                    payload = json.loads(frame)
                    if payload.get("MessageType") == "SubscriptionConfirmation":
                        reception(
                            db,
                            "subscribed",
                            json.dumps(
                                {
                                    "compression": payload.get("Message", {}).get(
                                        "CompressionEnabled"
                                    )
                                }
                            ),
                        )
                        delay = 1
                    elif (
                        payload.get("MessageType") in subscription["FilterMessageTypes"]
                    ):
                        store(db, payload, "aisstream", at, rights)
                    else:
                        reception(
                            db, "service_notice", "Non-AIS control message received"
                        )
                reception(db, "disconnected", "Stream ended")
        except asyncio.CancelledError:
            reception(db, "stopped")
            db.close()
            raise
        except SyncStateCorrupt:
            db.close()
            raise  # reconnecting cannot fix it
        except Exception as exc:
            reception(db, "disconnected", type(exc).__name__)
        await asyncio.sleep(delay + random.random())
        delay = min(delay * 2, 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--database", type=Path)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.config, args.database))
    except KeyboardInterrupt:
        pass
