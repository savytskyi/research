"""JSON API over stored market signals, for the dashboard and Telegram integrations.

frontend/server/research/marketSignals.ts runs ``python -m backend.analytics.market_signals.api <endpoint> '<json params>'``
for each /api/market-signals/<endpoint> request and relays the one JSON envelope printed here:
{"ok": true, "data": ...} or {"ok": false, "status": 400 | 404 | 503, "error": "..."}.

Nothing is computed here except query-time freshness/ranking (classify.freshness), so
a stored record and its API representation always agree. Python callers (a Telegram
bot, notebooks) can import ``handle`` directly.
"""

from datetime import datetime, timezone
import json
import sys

import duckdb

import backend.storage as storage

from . import config as signal_config
from .engine import FORMULAS, rank
from .store import SignalStore, computed
from backend.common.paths import ROOT

TIERS = ("high", "medium", "low", "noise", "insufficient_data")
DIRECTIONS = ("bullish", "bearish", "mixed", "neutral", "unknown")
TELEGRAM_LIMIT = 4096


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _int(params, name, default, low, high):
    raw = params.get(name)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(f"{name} must be an integer")
    if not low <= value <= high:
        raise ApiError(f"{name} must be within {low}..{high}")
    return value


def _flag(params, name):
    raw = params.get(name, "0")
    if raw not in ("0", "1", "true", "false"):
        raise ApiError(f"{name} must be 0 or 1")
    return raw in ("1", "true")


def _choice(params, name, allowed):
    value = params.get(name)
    if value and value not in allowed:
        raise ApiError(f"{name} must be one of {', '.join(allowed)}")
    return value or None


def _now(params):
    raw = params.get("as_of")
    if not raw:
        return datetime.now(timezone.utc)
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError("as_of must be an ISO date or timestamp")
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _since(params):
    raw = params.get("since")
    if not raw:
        return None
    try:
        datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError("since must be an ISO date or timestamp")
    return raw


def _latest(store, params):
    clauses, args = ["s.is_latest=1", "st.active=1"], []
    for name, column in (
        ("market", "s.market"),
        ("profile", "s.profile"),
        ("source", "st.source"),
    ):
        if params.get(name):
            clauses.append(f"{column}=?")
            args.append(params[name])
    rows = store.db.execute(
        f"""SELECT s.record FROM signals s JOIN series_state st ON st.series_key=s.series_key
        WHERE {" AND ".join(clauses)}""",
        args,
    )
    records = [json.loads(r[0]) for r in rows]
    if params.get("country"):
        records = [
            r
            for r in records
            if r["series"].get("country") == params["country"].upper()
        ]
    return records


def summarize(record):
    """Compact list item; the full record stays available from the signal endpoint."""
    base = record.get("primary_baseline") or {}
    return dict(
        id=record.get("id"),
        rank=record.get("rank"),
        headline=record.get("headline"),
        tier=record["tier"],
        series=record["series"],
        period=record["period"],
        value=record["value"],
        unit=record["unit"],
        frequency=record["frequency"],
        change=record["previous"].get("change"),
        pct_change=record["previous"].get("pct_change"),
        previous_period=record["previous"].get("reference_period"),
        wow=record["wow"].get("change"),
        mom=record["mom"].get("change"),
        yoy=record["yoy"].get("change"),
        yoy_pct=record["yoy"].get("pct_change"),
        seasonal_deviation=record["seasonal_level"].get("deviation"),
        seasonal_deviation_pct=record["seasonal_level"].get("deviation_pct"),
        percentile=record["level_distribution"].get("percentile"),
        anomaly_z=record["statistical"]["anomaly_z"],
        anomaly_method=record["statistical"]["anomaly_method"],
        primary_baseline=dict(
            kind=base.get("kind"),
            label=base.get("label"),
            value=base.get("value"),
            deviation=base.get("deviation"),
            units=base.get("units") or record["unit"],
        )
        if base
        else None,
        statistical_score=record["statistical"]["score"],
        impact_score=record["impact"].get("score"),
        impact_method=record["impact"].get("method"),
        significance=record["significance"],
        direction=record["direction"]["direction"],
        direction_market=record["direction"]["market"],
        direction_rationale=record["direction"]["rationale"],
        confidence=record["confidence"],
        positioning_state=record["direction"].get("positioning_state"),
        profile=record["relevance"].get("profile"),
        freshness=record["freshness"],
        development=record["development"],
        relevance=record["relevance"]["score"],
    )


def ranked(store, params, cfg):
    limit = _int(params, "limit", 25, 1, 500)
    records = rank(
        _latest(store, params),
        _now(params),
        cfg.scoring,
        include_stale=_flag(params, "include_stale"),
        include_revised=_flag(params, "include_revised"),
        min_tier=_choice(params, "min_tier", TIERS),
    )
    direction = _choice(params, "direction", DIRECTIONS)
    if direction:
        records = [r for r in records if r["direction"]["direction"] == direction]
    if _flag(params, "fresh_only"):
        records = [r for r in records if r["development"]["fresh_development"]]
    ids = {r["series"]["key"]: r for r in records}
    for row in store.db.execute("SELECT id, series_key FROM signals WHERE is_latest=1"):
        if row["series_key"] in ids:
            ids[row["series_key"]]["id"] = row["id"]
    return dict(
        as_of=_now(params).isoformat(timespec="seconds"),
        total=len(records),
        items=[summarize(r) for r in records[:limit]],
        status=_brief(store.last_ok_run()),
    )


def signal(store, params, cfg):
    sid = params.get("id")
    if not sid:
        raise ApiError("id is required")
    row = store.db.execute("SELECT * FROM signals WHERE id=?", (sid,)).fetchone()
    if row is None:
        raise ApiError(f"signal not found: {sid}", 404)
    record = json.loads(row["record"])
    current = rank(
        [record], _now(params), cfg.scoring, include_stale=True, include_revised=True
    )[0]
    current["id"] = sid
    return dict(
        record=current,
        history=_history(
            store, row["series_key"], _int(params, "history", 260, 0, 5000)
        ),
        changes=_changes(store, row["series_key"], 50),
    )


def series(store, params, cfg):
    key = params.get("key")
    if not key:
        raise ApiError("key is required (catalog:<series id> or pricing:<id>)")
    state = store.db.execute(
        "SELECT * FROM series_state WHERE series_key=?", (key,)
    ).fetchone()
    if state is None:
        raise ApiError(f"series not evaluated: {key}", 404)
    rows = store.db.execute(
        "SELECT id, record FROM signals WHERE series_key=? ORDER BY period DESC", (key,)
    ).fetchall()
    records = []
    for row in rows:
        record = rank(
            [json.loads(row["record"])],
            _now(params),
            cfg.scoring,
            include_stale=True,
            include_revised=True,
        )[0]
        record["id"] = row["id"]
        records.append(summarize(record))
    return dict(
        series=dict(state, meta=json.loads(state["meta"])),
        records=records,
        history=_history(store, key, _int(params, "history", 520, 0, 20000)),
        changes=_changes(store, key, 100),
    )


def _history(store, key, limit):
    rows = store.db.execute(
        """SELECT * FROM (SELECT * FROM signal_history WHERE series_key=? ORDER BY period DESC LIMIT ?)
        ORDER BY period""",
        (key, limit),
    )
    return [{k: r[k] for k in r.keys() if k != "series_key"} for r in rows]


def _changes(store, key, limit):
    return [
        dict(r)
        for r in store.db.execute(
            "SELECT * FROM observation_changes WHERE series_key=? ORDER BY id DESC LIMIT ?",
            (key, limit),
        )
    ]


def changes(store, params, cfg):
    kinds = ("new_period", "backfill", "revision", "withdrawal", "restoration")
    kind = _choice(params, "kind", kinds)
    since = _since(params)
    limit = _int(params, "limit", 100, 1, 1000)
    clauses, args = ["1=1"], []
    if kind:
        clauses.append("c.kind=?")
        args.append(kind)
    if since:
        clauses.append("c.detected_at>?")
        args.append(since)
    if _flag(params, "material_only"):
        clauses.append("c.material=1")
    rows = store.db.execute(
        f"""SELECT c.*, st.title, st.source, st.profile, st.relevance FROM observation_changes c
        LEFT JOIN series_state st ON st.series_key=c.series_key WHERE {" AND ".join(clauses)}
        ORDER BY c.detected_at DESC, c.id DESC LIMIT ?""",
        (*args, limit),
    )
    return dict(items=[dict(r) for r in rows])


def revisions(store, params, cfg):
    """Revisions are reported separately and never as fresh market developments."""
    return changes(store, dict(params, kind="revision"), cfg)


def disagreements(store, params, cfg):
    limit = _int(params, "limit", 50, 1, 500)
    flagged = not _flag(params, "include_unflagged")
    rows = store.db.execute(
        f"""SELECT record FROM disagreements {"WHERE flagged=1" if flagged else ""}
        ORDER BY score DESC, period DESC, id LIMIT ?""",
        (limit,),
    )
    run = store.last_ok_run()
    detail = json.loads(run["detail"]) if run and run["detail"] else {}
    return dict(
        items=[json.loads(r[0]) for r in rows],
        related_not_compared=detail.get("related_not_compared", [])[
            : _int(params, "related", 20, 0, 100)
        ],
    )


def digest(store, params, cfg):
    """Telegram-ready digest: ranked fresh developments as plain-text lines.

    since= (ISO) keeps only developments first detected after that time, so a poller
    can send each release once. The message is split to Telegram's 4096-character limit.
    """
    limit = _int(params, "limit", 10, 1, 50)
    since = _since(params)
    query = dict(params, min_tier=params.get("min_tier") or "low")
    records = rank(
        _latest(store, query), _now(params), cfg.scoring, min_tier=query["min_tier"]
    )
    if since:
        records = [
            r for r in records if (r["development"].get("detected_at") or "") > since
        ]
    records = (
        [r for r in records if r["development"]["fresh_development"]]
        if _flag(params, "fresh_only")
        else records
    )
    lines = []
    for r in records[:limit]:
        marker = {"bullish": "▲", "bearish": "▼", "mixed": "◆", "neutral": "•"}.get(
            r["direction"]["direction"], "•"
        )
        lines.append(f"{marker} [{r['tier'].upper()}] {r['headline']}")
    title = f"Oil Data Desk — market changes ({_now(params):%Y-%m-%d %H:%M} UTC)"
    messages, current = [], title
    for line in lines or ["No ranked market changes at or above the selected tier."]:
        if len(current) + 1 + len(line) > TELEGRAM_LIMIT:
            messages.append(current)
            current = line
        else:
            current += "\n" + line
    messages.append(current)
    return dict(
        as_of=_now(params).isoformat(timespec="seconds"),
        messages=messages,
        items=[summarize(r) for r in records[:limit]],
    )


def _brief(run):
    """A runs row without its (large) detail column."""
    if run is None:
        return None
    return {k: run[k] for k in run.keys() if k != "detail"}


def status(store, params, cfg):
    run = store.last_ok_run()
    latest = store.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    counts = dict(
        store.db.execute("""SELECT
        (SELECT COUNT(*) FROM series_state WHERE active=1) AS series,
        (SELECT COUNT(*) FROM signals) AS detail_records,
        (SELECT COUNT(*) FROM signal_history) AS history_rows,
        (SELECT COUNT(*) FROM observation_changes) AS changes,
        (SELECT COUNT(*) FROM disagreements WHERE flagged=1) AS disagreements_flagged""").fetchone()
    )
    return dict(
        engine_version=signal_config.ENGINE_VERSION,
        config_digest=cfg.digest,
        last_run=_brief(run),
        latest_attempt=_brief(latest),
        counts=counts,
        stale_config=bool(run and run["config_digest"] != cfg.digest),
    )


def formulas(store, params, cfg):
    return dict(
        formulas=FORMULAS,
        scoring=cfg.scoring,
        windows=cfg.raw["windows"],
        profiles=cfg.raw["profiles"],
    )


ENDPOINTS = dict(
    ranked=ranked,
    signal=signal,
    series=series,
    changes=changes,
    revisions=revisions,
    disagreements=disagreements,
    digest=digest,
    status=status,
    formulas=formulas,
)


def handle(endpoint, params, root=ROOT):
    if endpoint not in ENDPOINTS:
        raise ApiError(f"unknown endpoint: {endpoint}", 404)
    try:
        if not computed(root):
            raise ApiError(
                "market signals have not been computed yet; run python -m backend.analytics.market_signals.sync",
                503,
            )
        cfg = signal_config.load(root)
        store = SignalStore(root, readonly=True)
        with (
            store.db.reading()
        ):  # one read-only connection (research.duckdb) for the whole request
            return ENDPOINTS[endpoint](
                store, {k: str(v) for k, v in params.items()}, cfg
            )
    except (duckdb.Error, storage.StorageError, storage.LockTimeout) as error:
        raise ApiError(f"market signals store unavailable: {error}", 503)


def main(argv):
    if len(argv) not in (2, 3):
        print(
            json.dumps(
                dict(
                    ok=False,
                    status=400,
                    error="usage: python -m backend.analytics.market_signals.api <endpoint> [json params]",
                )
            )
        )
        return 2
    try:
        params = json.loads(argv[2]) if len(argv) == 3 else {}
        if not isinstance(params, dict):
            raise ApiError("params must be a JSON object")
        print(
            json.dumps(
                dict(ok=True, data=handle(argv[1], params)),
                allow_nan=False,
                default=str,
            )
        )
    except ApiError as error:
        print(json.dumps(dict(ok=False, status=error.status, error=str(error))))
    except json.JSONDecodeError:
        print(json.dumps(dict(ok=False, status=400, error="params must be valid JSON")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
