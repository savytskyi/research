"""Read the locally collected research database for the Crypto terminal."""

import argparse
from datetime import timedelta
import json

import backend.storage as storage
from backend.common.common import ROOT
from .research_metrics import ASSETS, METRICS
from .research_store import DB

DEFAULTS = {
    "network": ("btc", "addresses"),
    "stablecoins": ("all", "supply"),
    "defi": ("all", "tvl"),
    "assets": ("btc", "market_cap"),
}
DAYS = {"90d": 90, "1y": 365, "3y": 1095, "all": None}
KINDS = {
    "defi": ("Chain", "Protocol", "Yield pool", "Perpetual market"),
    "stablecoins": ("Stablecoin", "Chain"),
}
RANK_METRICS = {
    "defi": {
        "tvl",
        "tvl_share",
        "protocol_share",
        "dex",
        "dex_share",
        "fees",
        "revenue",
        "borrowed",
        "apy",
        "apy_base",
    },
    "stablecoins": {"supply", "net", "week", "peg"},
}
RANK_STABLE = {
    "supply": "snapshot_supply",
    "week": "snapshot_week",
    "net": "snapshot_day",
    "peg": "snapshot_peg",
}
PROTOCOL_TRAILING_RANKS = {
    f"rank_{metric}": metric for metric in ("fees", "revenue", "dex", "dex_share")
}
ASSETS_TO_NETWORK = {
    "market_cap": "market_cap",
    "circulating": "supply",
    "inflation": "inflation",
    "supply_change": "supply_change",
}


def asset_card(con, asset, metadata):
    rows = con.execute(
        """
        SELECT metric, max(day), arg_max(value, day)
        FROM crypto_research_daily WHERE section = 'assets' AND entity = ?
        GROUP BY metric
    """,
        [asset],
    ).fetchall()
    return {
        "entity": metadata,
        "values": [
            {
                "metric": metric,
                "day": day.isoformat(),
                "value": value,
                "label": METRICS["assets"][metric][0],
                "unit": METRICS["assets"][metric][1],
                "source": METRICS["assets"][metric][2],
            }
            for metric, day, value in rows
        ],
    }


def rankings(con, section, metric, kind):
    extra = {"perps"} if section == "defi" else {"cap", "dominance"}
    if not kind or metric not in RANK_METRICS[section] | extra:
        return []
    if section == "defi":
        rank_metric = f"rank_{metric}" if metric in RANK_METRICS[section] else metric
    else:
        rank_metric = (
            RANK_STABLE.get(metric, metric) if kind == "Stablecoin" else metric
        )
    fallback = metric
    if (
        section == "defi"
        and kind == "Protocol"
        and rank_metric in PROTOCOL_TRAILING_RANKS
    ):
        # These rankings measure a different period from the daily chart series.
        fallback = rank_metric
    rows = con.execute(
        """
        WITH candidates AS (
            SELECT e.entity, e.label, e.description, d.metric, d.day, d.value
            FROM crypto_research_daily d JOIN crypto_research_entities e USING (section, entity)
            WHERE d.section = ? AND e.kind = ? AND d.metric IN (?, ?)
        ), editions AS (
            SELECT *, max(day) OVER (PARTITION BY metric) AS last_day
            FROM candidates
        ), picked AS (
            SELECT * FROM editions
            WHERE day = last_day AND (metric = ? OR NOT EXISTS (SELECT 1 FROM candidates WHERE metric = ?))
        )
        SELECT entity, label, description, day, value FROM picked
        WHERE value <> 0 OR ? = 'peg'
        ORDER BY CASE WHEN ? = 'peg' THEN abs(value) ELSE value END DESC, entity
        LIMIT 25
    """,
        [
            section,
            kind,
            rank_metric,
            fallback,
            rank_metric,
            rank_metric,
            metric,
            metric,
        ],
    ).fetchall()
    return [
        {
            "id": key,
            "label": label,
            "description": desc,
            "day": day.isoformat(),
            "value": value,
        }
        for key, label, desc, day, value in rows
    ]


def chart_series(con, section, metric, entities, days):
    if not entities:
        return []
    keys = [item["id"] for item in entities]
    cutoff = con.execute(
        """
        SELECT max(day) FROM crypto_research_daily
        WHERE section = ? AND metric = ? AND entity = ANY(?)
    """,
        [section, metric, keys],
    ).fetchone()[0]
    if cutoff is None:
        return []
    cutoff = cutoff - timedelta(days=days) if days else None
    rows = con.execute(
        """
        SELECT entity, epoch_ms(day::TIMESTAMP), value FROM crypto_research_daily
        WHERE section = ? AND metric = ? AND entity = ANY(?) AND (? IS NULL OR day > ?)
        ORDER BY day
    """,
        [section, metric, keys, cutoff, cutoff],
    ).fetchall()
    result = {item["id"]: {**item, "points": []} for item in entities}
    for key, timestamp, value in rows:
        result[key]["points"].append([timestamp, value])
    return list(result.values())


def read_research(
    root, section, entity="", metric="", period="1y", compare="", kind=""
):
    available = METRICS[section]
    default_entity, default_metric = DEFAULTS[section]
    selected = entity or default_entity
    known_kinds = KINDS.get(section, ())
    kind = kind if kind in known_kinds else (known_kinds[0] if known_kinds else "")
    if section == "defi" and metric == "perps":
        known_kinds = ("Perpetual market",)
        kind = known_kinds[0]
    if section == "defi" and metric in ("apy", "apy_base"):
        known_kinds = ("Yield pool",)
        kind = known_kinds[0]
    result = {
        "entity": selected,
        "metric": metric or default_metric,
        "rankKind": kind,
        "rankKinds": known_kinds,
        "metrics": [],
        "options": [],
        "series": [],
        "rankings": [],
        "fundamentals": None,
        "relatedNetwork": None,
        "chains": [],
    }
    db = storage.for_root(
        root, overrides={"lock_timeout": 3, "read_idle_seconds": 0}
    ).database_for(DB)
    if not db.path.is_file():
        return result
    with db.read() as con:
        all_entities = {
            key: {"id": key, "label": label, "kind": entity_kind, "description": desc}
            for key, label, entity_kind, desc in con.execute(
                """
                SELECT entity, label, kind, description FROM crypto_research_entities WHERE section = ?
            """,
                [section],
            ).fetchall()
        }
        if section == "assets":
            for key, (_, label, _) in ASSETS.items():
                all_entities.setdefault(
                    key, {"id": key, "label": label, "kind": "Asset", "description": ""}
                )
        coverage = {}
        trailing = (
            PROTOCOL_TRAILING_RANKS if section == "defi" and kind == "Protocol" else {}
        )
        ranked_metrics = set()
        for key, metric_id in con.execute(
            """
            SELECT DISTINCT entity, metric FROM crypto_research_daily WHERE section = ? AND metric = ANY(?)
        """,
            [section, [*available, *trailing]],
        ).fetchall():
            if metric_id in trailing:
                if all_entities.get(key, {}).get("kind") == kind:
                    ranked_metrics.add(trailing[metric_id])
            elif key in all_entities:
                coverage.setdefault(metric_id, set()).add(key)
        for key, (label, unit, source) in available.items():
            if key not in coverage and key not in ranked_metrics:
                continue
            result["metrics"].append(
                {"id": key, "label": label, "unit": unit, "source": source}
            )
        if section == "assets" and selected in all_entities:
            result["fundamentals"] = asset_card(con, selected, all_entities[selected])
            result["relatedNetwork"] = (
                {"id": selected, "metrics": ASSETS_TO_NETWORK}
                if selected in ("btc", "eth", "ltc", "doge")
                else None
            )
        metric = result["metric"]
        if (
            metric not in coverage
            and metric not in ranked_metrics
            and result["metrics"]
        ):
            metric = result["metric"] = result["metrics"][0]["id"]
        options = sorted(
            (all_entities[key] for key in coverage.get(metric, ())),
            key=lambda item: (item["kind"] != "Global", item["kind"], item["label"]),
        )
        result["options"] = options
        option_ids = {item["id"] for item in options}
        if selected not in option_ids and options and section != "assets":
            selected = (
                default_entity if default_entity in option_ids else options[0]["id"]
            )
            result["entity"] = selected
        keys = [key for key in dict.fromkeys((selected, compare)) if key in option_ids]
        result["series"] = chart_series(
            con, section, metric, [all_entities[key] for key in keys], DAYS[period]
        )
        if known_kinds:
            result["rankings"] = rankings(con, section, metric, kind)
        if section == "stablecoins" and selected.startswith("coin:"):
            result["chains"] = con.execute(
                """
                SELECT substring(metric, 7), day::VARCHAR, value
                FROM crypto_research_daily
                WHERE section = 'stablecoins' AND entity = ? AND metric LIKE 'chain:%'
                    AND day = (SELECT max(day) FROM crypto_research_daily
                               WHERE section = 'stablecoins' AND entity = ? AND metric = 'snapshot_supply')
                ORDER BY value DESC, metric LIMIT 20
            """,
                [selected, selected],
            ).fetchall()
        result["assets"] = list(all_entities.values()) if section == "assets" else []
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("section", choices=DEFAULTS)
    parser.add_argument("--entity", default="")
    parser.add_argument("--metric", default="")
    parser.add_argument("--period", choices=DAYS, default="1y")
    parser.add_argument("--compare", default="")
    parser.add_argument("--kind", default="")
    args = parser.parse_args()
    print(
        json.dumps(
            read_research(ROOT, **vars(args)), separators=(",", ":"), allow_nan=False
        )
    )


if __name__ == "__main__":
    main()
