from datetime import date, datetime, timedelta, timezone

import pytest

import backend.storage as storage
from backend.markets.crypto import research_store
from backend.markets.crypto.research_api import read_research
from backend.markets.crypto.research_providers import (
    coin_metrics,
    gecko,
    stable_history,
)
from backend.markets.crypto.research_store import (
    DB,
    Batch,
    reconcile_supply_changes,
    supply_change_discrepancies,
)


def test_coin_metrics_pages_keep_constraints_and_skip_unavailable_values():
    class Client:
        def coin_catalog(self):
            return {"SplyCur": {"btc"}, "CapMVRVCur": {"btc"}, "CapMrktCurUSD": {"btc"}}

        def get(self, host, path, params):
            assert params["assets"] == "btc"
            if "next_page_token" in params:
                return {
                    "data": [
                        {"time": "2025-01-03", "SplyCur": "11", "CapMVRVCur": None}
                    ]
                }
            return {
                "data": [
                    {
                        "time": "2025-01-02",
                        "SplyCur": "10",
                        "CapMVRVCur": "2",
                        "CapMrktCurUSD": "200",
                    }
                ],
                "next_page_token": "cursor",
            }

    batch = Batch()
    coin_metrics(Client(), batch, "btc", None, date(2025, 1, 4))
    assert batch.points["network", "btc", "supply", date(2025, 1, 3)] == 11
    assert batch.points["network", "btc", "realized_cap", date(2025, 1, 2)] == 100
    assert ("network", "btc", "mvrv", date(2025, 1, 3)) not in batch.points


def test_stablecoin_cap_uses_published_usd_while_change_preserves_gaps():
    class Client:
        def get(self, host, path, params):
            assert params == {"stablecoin": "1"}
            return [
                {
                    "date": "2025-01-01",
                    "totalCirculating": {"peggedUSD": 100},
                    "totalCirculatingUSD": {"peggedUSD": 95},
                },
                {"date": "2025-01-03", "totalCirculating": {"peggedUSD": 130}},
            ]

    batch = Batch()
    stable_history(
        Client(),
        batch,
        "all",
        "Tether",
        date(2025, 1, 4),
        coin="1",
        kind="Stablecoin",
        totals={date(2025, 1, 1): 400},
    )
    assert batch.points["stablecoins", "coin:1", "cap", date(2025, 1, 1)] == 95
    assert batch.points["stablecoins", "coin:1", "dominance", date(2025, 1, 1)] == 25
    assert ("stablecoins", "coin:1", "net", date(2025, 1, 3)) not in batch.points


@pytest.mark.integration
def test_asset_research_maps_metrics_to_network_without_extra_supply_history(tmp_path):
    day = date(2025, 1, 3)
    batch = Batch()
    for asset, label in (("btc", "Bitcoin"), ("sol", "Solana")):
        batch.entity("assets", asset, label, "Asset")
        batch.point("assets", asset, "circulating", day, 100)
    batch.entity("network", "btc", "Bitcoin", "Network")
    batch.point("network", "btc", "supply", day, 101)
    batch.commit(tmp_path)

    bitcoin = read_research(tmp_path, "assets", entity="btc", metric="circulating")
    assert bitcoin["relatedNetwork"] == {
        "id": "btc",
        "metrics": {
            "market_cap": "market_cap",
            "circulating": "supply",
            "inflation": "inflation",
            "supply_change": "supply_change",
        },
    }
    assert bitcoin["series"][0]["points"][0][1] == 100
    assert "supplyHistory" not in bitcoin

    solana = read_research(tmp_path, "assets", entity="sol", metric="circulating")
    assert solana["relatedNetwork"] is None
    assert "supplyHistory" not in solana


@pytest.mark.integration
def test_research_refresh_upserts_revisions_without_deleting_history(tmp_path):
    first, second = date(2025, 1, 1), date(2025, 1, 2)
    batch = Batch()
    batch.entity("stablecoins", "coin:1", "Tether", "Stablecoin")
    batch.point("stablecoins", "coin:1", "supply", first, 98)
    batch.point("stablecoins", "coin:1", "supply", second, 100)
    batch.commit(tmp_path)
    refresh = Batch()
    refresh.point("stablecoins", "coin:1", "supply", second, 101)
    refresh.point("stablecoins", "coin:1", "snapshot_supply", second, 102)
    refresh.commit(tmp_path)
    view = read_research(tmp_path, "stablecoins", entity="coin:1", period="all")
    assert [point[1] for point in view["series"][0]["points"]] == [98, 101]
    assert view["rankings"][0]["value"] == 102


def publish_stablecoin_history(root, amounts):
    class Client:
        def get(self, host, path, params):
            assert params == {"stablecoin": "1"}
            return [
                {"date": day.isoformat(), "totalCirculating": {"peggedUSD": amount}}
                for day, amount in amounts.items()
            ]

    batch = Batch()
    stable_history(
        Client(),
        batch,
        "all",
        "Tether",
        max(amounts) + timedelta(days=1),
        coin="1",
        kind="Stablecoin",
    )
    batch.commit(root)


def stablecoin_points(root, metric):
    view = read_research(
        root, "stablecoins", entity="coin:1", metric=metric, period="all"
    )
    if view["metric"] != metric or not view["series"]:
        return {}
    return {
        datetime.fromtimestamp(timestamp / 1000, timezone.utc).date(): value
        for timestamp, value in view["series"][0]["points"]
    }


@pytest.mark.integration
def test_stablecoin_partial_revision_matches_full_refresh(tmp_path):
    day = date(2025, 5, 8)
    prev_week, prev_day = day - timedelta(days=7), day - timedelta(days=1)
    next_day, next_week = day + timedelta(days=1), day + timedelta(days=7)
    levels = {prev_week: 100, prev_day: 100, day: 130, next_day: 140, next_week: 170}
    partial, complete = tmp_path / "partial", tmp_path / "complete"
    publish_stablecoin_history(partial, levels)
    assert stablecoin_points(partial, "net") == {day: 30, next_day: 10}
    assert stablecoin_points(partial, "week") == {day: 30, next_week: 40}

    for revision in (80, 0):
        publish_stablecoin_history(partial, {day: revision, prev_day: None})
        expected_daily = {day: revision - 100, next_day: 140 - revision}
        expected_weekly = {day: revision - 100, next_week: 170 - revision}
        assert stablecoin_points(partial, "net") == expected_daily
        assert stablecoin_points(partial, "week") == expected_weekly
        levels[day] = revision
        publish_stablecoin_history(complete, levels)
        publish_stablecoin_history(partial, {day: revision})
        for metric, expected in (
            ("supply", levels),
            ("net", expected_daily),
            ("week", expected_weekly),
        ):
            assert (
                stablecoin_points(partial, metric)
                == stablecoin_points(complete, metric)
                == expected
            )

    publish_stablecoin_history(partial, {next_day: 0, next_week: 0})
    assert stablecoin_points(partial, "net")[next_day] == 0
    assert stablecoin_points(partial, "week")[next_week] == 0


@pytest.mark.integration
def test_stablecoin_missing_evidence_withdraws_stale_changes(tmp_path):
    day = date(2025, 5, 8)
    previous = day - timedelta(days=1)
    orphan = day + timedelta(days=7)
    legacy = Batch()
    legacy.point("stablecoins", "coin:1", "net", day, 30)
    legacy.point("stablecoins", "coin:1", "week", orphan, 50)
    legacy.point("stablecoins", "coin:1", "snapshot_supply", previous, 100)
    legacy.point("stablecoins", "coin:1", "cap", previous, 100)
    legacy.point("stablecoins", "coin:2", "supply", previous, 100)
    legacy.commit(tmp_path)
    publish_stablecoin_history(tmp_path, {day: 80})
    assert stablecoin_points(tmp_path, "net") == {}
    assert stablecoin_points(tmp_path, "week") == {}

    db = storage.for_root(tmp_path).database_for(DB)
    with db.read() as con:
        assert supply_change_discrepancies(con) == []
        assert con.execute(
            "SELECT count(*) FROM crypto_research_daily WHERE metric IN ('cap', 'snapshot_supply', 'supply')"
        ).fetchone() == (4,)


@pytest.mark.integration
def test_stablecoin_discrepancy_check_and_repair(tmp_path):
    first, second = date(2025, 5, 1), date(2025, 5, 2)
    weekly = first + timedelta(days=7)
    publish_stablecoin_history(tmp_path, {first: 100, second: 80, weekly: 0})
    db = storage.for_root(tmp_path).database_for(DB)
    with db.write() as con:
        con.execute("UPDATE crypto_research_daily SET value = 30 WHERE metric = 'net'")
        con.execute("DELETE FROM crypto_research_daily WHERE metric = 'week'")
        con.execute(
            "INSERT INTO crypto_research_daily VALUES ('stablecoins', 'coin:1', 'week', ?, 10)",
            [second],
        )
    with db.read() as con:
        assert supply_change_discrepancies(con) == [
            ("stablecoins", "coin:1", "net", second, 30, -20),
            ("stablecoins", "coin:1", "week", second, 10, None),
            ("stablecoins", "coin:1", "week", weekly, None, -100),
        ]
    assert stablecoin_points(tmp_path, "net") == {second: 30}
    with db.write() as con:
        reconcile_supply_changes(con)
    with db.read() as con:
        assert supply_change_discrepancies(con) == []
    assert stablecoin_points(tmp_path, "supply") == {first: 100, second: 80, weekly: 0}
    assert stablecoin_points(tmp_path, "net") == {second: -20}
    assert stablecoin_points(tmp_path, "week") == {weekly: -100}


@pytest.mark.integration
def test_stablecoin_reconciliation_rolls_back_supply_and_changes(tmp_path, monkeypatch):
    first, second = date(2025, 5, 1), date(2025, 5, 2)
    publish_stablecoin_history(tmp_path, {first: 100, second: 130})

    def fail_after_reconciling(con, *, from_batch):
        reconcile_supply_changes(con, from_batch=from_batch)
        raise RuntimeError("interrupted refresh")

    monkeypatch.setattr(
        research_store, "reconcile_supply_changes", fail_after_reconciling
    )
    with pytest.raises(RuntimeError, match="interrupted refresh"):
        publish_stablecoin_history(tmp_path, {second: 80})
    assert stablecoin_points(tmp_path, "supply") == {first: 100, second: 130}
    assert stablecoin_points(tmp_path, "net") == {second: 30}


def publish_supply(root, section, amounts):
    today = max(amounts) + timedelta(days=1)

    class Client:
        def coin_catalog(self):
            return {"SplyCur": {"btc"}}

        def get(self, host, path, params):
            if section == "network":
                assert params["start_time"] == min(amounts).isoformat()
                return {
                    "data": [
                        {"time": day.isoformat(), "SplyCur": value}
                        for day, value in amounts.items()
                    ]
                }
            assert path == "/api/v3/coins/markets"
            return [
                {
                    "id": "bitcoin",
                    "last_updated": day.isoformat(),
                    "circulating_supply": value,
                }
                for day, value in amounts.items()
            ]

    batch = Batch()
    if section == "network":
        coin_metrics(Client(), batch, "btc", min(amounts), today)
    else:
        gecko(Client(), batch, today)
    batch.commit(root)


def supply_points(root, section, metric):
    with storage.for_root(root).read(DB) as con:
        return dict(
            con.execute(
                """
            SELECT day, value FROM crypto_research_daily
            WHERE section = ? AND entity = 'btc' AND metric = ?
        """,
                [section, metric],
            ).fetchall()
        )


@pytest.mark.integration
@pytest.mark.parametrize("section", ["network", "assets"])
def test_supply_revisions_reconcile_refresh_boundaries_and_match_full_refresh(
    tmp_path, section
):
    partial, complete = tmp_path / "partial", tmp_path / "complete"
    # The leap day makes 365 days distinct from a calendar year.
    pivot = date(2024, 2, 29)
    previous, next_day = pivot - timedelta(days=1), pivot + timedelta(days=1)
    annual, next_year = pivot - timedelta(days=365), pivot + timedelta(days=365)
    levels = {annual: 100, previous: 100, pivot: 100, next_day: 110, next_year: 180}
    publish_supply(partial, section, levels)
    assert supply_points(partial, section, "supply_change")[next_day] == 10

    # A single date revises the current endpoint and the bases of two retained dates.
    publish_supply(partial, section, {pivot: 120})
    assert supply_points(partial, section, "supply_change") == {
        pivot: 20,
        next_day: -10,
    }
    assert supply_points(partial, section, "inflation") == pytest.approx(
        {pivot: 20, next_year: 50}
    )

    # Revise the other endpoints and repeat the same partial batch.
    revisions = {annual: 120, next_day: 120, next_year: 0}
    publish_supply(partial, section, revisions)
    publish_supply(partial, section, revisions)
    publish_supply(complete, section, levels | {pivot: 120} | revisions)
    for metric, expected in {
        "supply_change": {pivot: 20, next_day: 0},
        "inflation": {pivot: 0, next_year: -100},
    }.items():
        assert (
            supply_points(partial, section, metric)
            == supply_points(complete, section, metric)
            == expected
        )


@pytest.mark.integration
@pytest.mark.parametrize(
    "section,supply", [("network", "supply"), ("assets", "circulating")]
)
def test_supply_comparisons_require_exact_finite_evidence(tmp_path, section, supply):
    base = date(2024, 2, 29)
    next_day, next_year = base + timedelta(days=1), base + timedelta(days=365)
    publish_supply(tmp_path, section, {base: 100, next_day: 90, next_year: 80})
    for invalid_base in (0, -1):
        publish_supply(tmp_path, section, {base: invalid_base})
        assert supply_points(tmp_path, section, "inflation") == {}
        assert supply_points(tmp_path, section, "supply_change") == {
            next_day: 90 - invalid_base
        }

    orphan = next_year + timedelta(days=1)
    other_section = "assets" if section == "network" else "network"
    other_supply = "circulating" if section == "network" else "supply"
    with storage.for_root(tmp_path).write(DB) as con:
        con.executemany(
            "INSERT INTO crypto_research_daily VALUES (?, ?, ?, ?, ?)",
            [
                (section, "btc", "supply_change", orphan, 9),
                (section, "btc", "inflation", orphan, 9),
                (section, "btc", "inflation", next_year, 9),
                (section, "btc", "maximum", orphan, 90),
                (section, "eth", supply, orphan, 90),
                (other_section, "btc", other_supply, orphan, 90),
            ],
        )
        con.execute(
            """
            DELETE FROM crypto_research_daily
            WHERE section = ? AND entity = 'btc' AND metric = ? AND day = ?
        """,
            [section, supply, base],
        )
    publish_supply(tmp_path, section, {next_day: 95})
    assert supply_points(tmp_path, section, "supply_change") == {orphan: 9}
    assert supply_points(tmp_path, section, "inflation") == {next_year: 9}
    # The other orphans have no endpoint in the partial batch. The assessment
    # finds them across the entire history without changing any observations.
    db = storage.for_root(tmp_path).database_for(DB)
    with db.read() as con:
        assert supply_change_discrepancies(con) == [
            (section, "btc", "inflation", next_year, 9, None),
            (section, "btc", "supply_change", orphan, 9, None),
        ]
    with db.write() as con:
        reconcile_supply_changes(con)
    assert supply_points(tmp_path, section, "supply_change") == {}
    assert supply_points(tmp_path, section, "inflation") == {}
    assert supply_points(tmp_path, section, "maximum") == {orphan: 90}
    assert supply_points(tmp_path, other_section, other_supply) == {orphan: 90}

    # Both levels can be finite while their percentage change overflows.
    publish_supply(tmp_path, section, {base: 1e-310, next_year: 1e300})
    assert supply_points(tmp_path, section, "inflation") == {}


@pytest.mark.integration
@pytest.mark.parametrize(
    "section,supply", [("network", "supply"), ("assets", "circulating")]
)
def test_supply_revisions_roll_back_with_their_derivatives(
    tmp_path, monkeypatch, section, supply
):
    base = date(2024, 2, 29)
    next_day, next_year = base + timedelta(days=1), base + timedelta(days=365)
    levels = {base: 100, next_day: 110, next_year: 150}
    publish_supply(tmp_path, section, levels)

    def fail_after_reconciling(con, *, from_batch):
        reconcile_supply_changes(con, from_batch=from_batch)
        raise RuntimeError("interrupted refresh")

    monkeypatch.setattr(
        research_store, "reconcile_supply_changes", fail_after_reconciling
    )
    with pytest.raises(RuntimeError, match="interrupted refresh"):
        publish_supply(tmp_path, section, {base: 0})
    assert supply_points(tmp_path, section, supply) == levels
    assert supply_points(tmp_path, section, "supply_change") == {next_day: 10}
    assert supply_points(tmp_path, section, "inflation") == {next_year: 50}


def test_protocol_dimensions_include_entity_without_a_tvl_listing():
    from backend.markets.crypto.research_providers import dimensions

    class Client:
        def get(self, host, path, params):
            assert path == "/summary/fees/example"
            return {"displayName": "Example", "totalDataChart": [(1735689600, 100)]}

    batch = Batch()
    dimensions(Client(), batch, "fees", date(2025, 1, 2), protocol="example")
    assert batch.entities["defi", "protocol:example"] == ("Example", "Protocol", "")
    assert batch.points["defi", "protocol:example", "fees", date(2025, 1, 1)] == 100


@pytest.mark.integration
@pytest.mark.parametrize(
    ("daily", "trailing"),
    [(True, False), (False, True), (True, True), (False, False)],
    ids=["daily-only", "snapshot-only", "both", "missing"],
)
def test_protocol_rankings_use_only_trailing_snapshots(tmp_path, daily, trailing):
    snapshot_day = date(2025, 1, 2)
    daily_day = date(2025, 1, 3)
    protocol = "protocol:example"
    metrics = [
        ("fees", "USD", 40, 1000),
        ("revenue", "USD", 20, 500),
        ("dex", "USD", 400, 10000),
        ("dex_share", "%", 4, 12.5),
    ]
    batch = Batch()
    batch.entity("defi", protocol, "Example", "Protocol")
    batch.entity("defi", "chain:example", "Example chain", "Chain")
    for metric, _, daily_value, trailing_value in metrics:
        batch.point("defi", "chain:example", metric, daily_day, daily_value * 2)
        if daily:
            batch.point("defi", protocol, metric, daily_day, daily_value)
        if trailing:
            batch.point(
                "defi", protocol, f"rank_{metric}", snapshot_day, trailing_value
            )
    batch.commit(tmp_path)

    for metric, unit, daily_value, trailing_value in metrics:
        view = read_research(
            tmp_path, "defi", entity=protocol, metric=metric, kind="Protocol"
        )
        assert view["metric"] == metric
        assert (
            next(item["unit"] for item in view["metrics"] if item["id"] == metric)
            == unit
        )
        assert [(row["id"], row["day"], row["value"]) for row in view["rankings"]] == (
            [(protocol, snapshot_day.isoformat(), trailing_value)] if trailing else []
        )
        protocol_series = [
            item["points"] for item in view["series"] if item["id"] == protocol
        ]
        assert [point[1] for points in protocol_series for point in points] == (
            [daily_value] if daily else []
        )
        chains = read_research(tmp_path, "defi", metric=metric, kind="Chain")
        assert [(row["day"], row["value"]) for row in chains["rankings"]] == [
            (daily_day.isoformat(), daily_value * 2)
        ]


@pytest.mark.integration
def test_protocol_trailing_snapshot_is_available_without_daily_series(tmp_path):
    batch = Batch()
    batch.entity("defi", "protocol:example", "Example", "Protocol")
    batch.point("defi", "protocol:example", "rank_fees", date(2025, 1, 2), 1000)
    batch.commit(tmp_path)

    view = read_research(tmp_path, "defi", metric="fees", kind="Protocol")
    assert [(item["id"], item["unit"]) for item in view["metrics"]] == [("fees", "USD")]
    assert view["series"] == []
    assert [(row["day"], row["value"]) for row in view["rankings"]] == [
        ("2025-01-02", 1000)
    ]
