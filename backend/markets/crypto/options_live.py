"""Batched Deribit trade streaming in the existing dashboard market-data worker."""

import json
import logging
from time import monotonic

import websocket

from backend.common.common import atomic_write_json
from .deribit import ASSETS, trade_row
from .sync_options import iso, ms, write_rows

from backend.common.data_providers import enabled

log = logging.getLogger(__name__)
URL = "wss://www.deribit.com/ws/api/v2"


def stream(root, db, stop):
    config = json.loads((root / "config" / "crypto_options.json").read_text())
    assets = tuple(a for a in ASSETS if a in config["assets"])
    if not assets or not config["enabled"] or not config["live_trades"]:
        return
    currencies = (*assets, "USDC") if config["linear_usdc"] else assets
    channels = {f"trades.option.{c}.100ms": c for c in currencies}
    status_path = root / "state" / "crypto_options_live.json"
    pending = {}
    latest = None
    delay = 1

    def status(state, detail=None):
        atomic_write_json(
            dict(state=state, latest=iso(latest), detail=detail, checked=ms()),
            status_path,
        )

    def send(ws, method, params=None, request=1):
        ws.send(
            json.dumps(
                dict(
                    jsonrpc="2.0",
                    id=request,
                    method=f"public/{method}",
                    params=params or {},
                )
            )
        )

    def flush():
        nonlocal latest
        if not pending or not db.path.is_file():
            return
        with db.write(priority="urgent") as con:
            write_rows(con, "trades", list(pending.values()), distinct=True)
        latest = max(latest or 0, *(r["event"] for r in pending.values()))
        pending.clear()

    while not stop.is_set():
        if not enabled("deribit", root):
            stop.wait(1)
            continue
        ws = None
        try:
            ws = websocket.create_connection(URL, timeout=8)
            ws.settimeout(2)
            send(ws, "subscribe", {"channels": list(channels)})
            send(ws, "set_heartbeat", {"interval": 30}, request=2)
            last_seen = monotonic()
            next_flush = last_seen + 60
            connected = False
            while not stop.is_set() and enabled("deribit", root):
                now = monotonic()
                if now - last_seen > 75:
                    raise TimeoutError("No Deribit messages for 75 seconds")
                if now >= next_flush or len(pending) >= 5000:
                    flush()
                    if len(pending) >= 5000:
                        raise ValueError(
                            "Deribit storage is unavailable. REST will retry the window."
                        )
                    if connected:
                        status("streaming")
                    next_flush = now + 60
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    raise ConnectionError("Deribit closed the WebSocket")
                last_seen = monotonic()
                packet = json.loads(raw)
                if "error" in packet:
                    raise ValueError(packet["error"])
                if packet.get("id") == 1:
                    if set(packet["result"]) != channels.keys():
                        raise ValueError(
                            "Deribit did not confirm every option trade channel"
                        )
                    connected = True
                    delay = 1
                    status("streaming")
                params = packet.get("params", {})
                if (
                    packet.get("method") == "heartbeat"
                    and params.get("type") == "test_request"
                ):
                    send(ws, "test", request=3)
                currency = channels.get(params.get("channel"))
                if currency is None:
                    continue
                received = ms()
                for item in params["data"]:
                    row = trade_row(item, currency, received, assets)
                    if row is not None:
                        pending[currency, row["id"]] = row
        except Exception as error:
            log.warning("Deribit trade stream: %s", error)
            status("reconnecting", str(error)[:200])
        finally:
            if ws is not None:
                ws.close(timeout=1)
            try:
                flush()
            except Exception:
                log.exception(
                    "Could not flush Deribit trades. Scheduled REST repairs missed trades."
                )
            if len(pending) >= 5000:
                pending.clear()
        if not stop.is_set():
            stop.wait(delay)
            delay = min(delay * 2, 60)
