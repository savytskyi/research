"""A small cross-run budget for optional equities requests on the shared IBKR session."""

import json
import os
import time

from backend.common.common import atomic_write_json
from backend.common.common import read_json
from backend.markets.options.availability import CLOSED, availability_status
from backend.markets.options.market_data_lock import LOCK as MARKET_DATA_LOCK
from backend.markets.pricing.futures_history import options_lane_busy

from .providers import Unavailable


class BrokerDeferred(Unavailable):
    """The request did not reach IBKR because shared capacity was unavailable."""


def broker_busy(root):
    if availability_status(root).get("expected_offline"):
        return CLOSED
    if busy := options_lane_busy(root):
        return busy
    holder = read_json(root / MARKET_DATA_LOCK, {}) or {}
    # A caller that already holds the lines may use them.
    if holder.get("pid") and str(holder["pid"]) != str(os.getpid()):
        try:
            os.kill(int(holder["pid"]), 0)
        except (ProcessLookupError, TypeError, ValueError):
            return None
        except PermissionError:
            pass
        return (
            f"IBKR market-data lines held by {holder.get('job') or 'another collector'}"
        )
    return None


class BrokerBudget:
    """Called under the equity sync or stream lock, plus the shared budget lock."""

    def __init__(self, root, lock_dir, clock=time.time):
        self.root = root
        self.lock_dir = lock_dir
        self.clock = clock
        self.reserved = 0
        self.occupied_at_first_reservation = None

    def __call__(self, key):
        from backend.storage.locks import try_flock

        if busy := broker_busy(self.root):
            raise BrokerDeferred(busy)
        lock = try_flock(self.lock_dir / "equity_ibkr_budget.lock", exclusive=True)
        if lock is None:
            raise BrokerDeferred("another equity request is reserving broker capacity")
        try:
            path = self.root / "state/equity_ibkr_requests.json"
            now = self.clock()
            recent = [
                (at, request)
                for at, request in (read_json(path, []) or [])
                if at > now - 600
            ]
            if self.occupied_at_first_reservation is None:
                self.occupied_at_first_reservation = len(recent)
            signature = json.dumps(key)
            if len(recent) >= 12 or any(
                at > now - 15 and request == signature for at, request in recent
            ):
                raise BrokerDeferred(
                    "equity IBKR request budget exhausted or identical request too recent"
                )
            atomic_write_json([*recent, (now, signature)], path)
            self.reserved += 1
        finally:
            lock.release()
