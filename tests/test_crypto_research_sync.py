import ast
from datetime import date, datetime, timedelta
from io import BytesIO
import json
from urllib.parse import urlsplit

import pytest
import requests

import backend.storage as storage
from backend.common import data_providers
from backend.common.collector_config import CONFIG, collection_config
from backend.markets.crypto import http, research_sync, sync_research
from backend.markets.crypto.research_api import read_research
from backend.markets.crypto.research_metrics import NETWORKS
from backend.markets.crypto.research_store import DB
from backend.orchestration import source_status

pytestmark = pytest.mark.integration

TODAY = date(2025, 1, 3)
OBSERVED = "2025-01-02"
TIMESTAMP = 1735776000
NETWORK_PROVIDERS = {"coin_metrics", "blockchain_com", "blockchair", "publicnode"}
PROVIDERS = NETWORK_PROVIDERS | {"coingecko", "defillama", "dydx"}


def publisher_response(path):
    if path == "/v4/catalog/asset-metrics":
        return {
            "data": [
                {
                    "metric": "TxCnt",
                    "frequencies": [{"frequency": "1d", "assets": list(NETWORKS)}],
                }
            ]
        }
    if path == "/v4/timeseries/asset-metrics":
        return {"data": [{"time": OBSERVED, "TxCnt": "23"}]}
    if path.startswith("/charts/"):
        return {"values": [{"x": TIMESTAMP, "y": 10}]}
    if path == "/ethereum/blocks":
        return {"data": [{"date": OBSERVED, "sum(burned_total)": 10**18}]}
    if path == "/ethereum/stats":
        return {"data": {"volume_24h_approximate": 2 * 10**18}}
    if path == "/eth/v1/beacon/headers/finalized":
        return {
            "data": {"header": {"message": {"slot": (TIMESTAMP - 1606824023) // 12}}}
        }
    if path.startswith("/lighthouse/validator_inclusion/"):
        return {"data": {"current_epoch_active_gwei": 10**9}}
    if path.startswith("/v4/candles/perpetualMarkets/"):
        return {"candles": [{"startedAt": OBSERVED, "usdVolume": 5}]}
    if path == "/stablecoins":
        return {
            "peggedAssets": [
                {
                    "id": "1",
                    "name": "Tether",
                    "symbol": "USDT",
                    "gecko_id": "tether",
                    "pegType": "peggedUSD",
                    "circulating": {"peggedUSD": 10},
                }
            ]
        }
    if path.startswith("/stablecoincharts/"):
        return [{"date": OBSERVED, "totalCirculating": {"peggedUSD": 10}}]
    if path == "/stablecoinprices":
        return [{"date": OBSERVED, "prices": {"tether": 1}}]
    if path.startswith("/v2/historicalChainTvl"):
        return [{"date": OBSERVED, "tvl": 10}]
    if path == "/v2/chains":
        return [{"name": "Ethereum", "tvl": 10}]
    if path == "/protocols":
        return [{"slug": "aave-v3", "name": "Aave V3", "category": "Lending", "tvl": 5}]
    if path.startswith("/protocol/"):
        return {
            "name": path.rsplit("/", 1)[-1],
            "tvl": [{"date": OBSERVED, "totalLiquidityUSD": 10}],
        }
    if path.startswith(("/overview/", "/summary/")):
        return {"name": path.rsplit("/", 1)[-1], "totalDataChart": [[TIMESTAMP, 10]]}
    if path == "/pools":
        return {
            "data": [
                {
                    "pool": "pool",
                    "project": "aave",
                    "symbol": "USDC",
                    "chain": "Ethereum",
                    "tvlUsd": 10,
                }
            ]
        }
    if path == "/chart/pool":
        return {"data": [{"timestamp": OBSERVED, "tvlUsd": 10}]}
    pytest.fail(f"Unexpected request: {path}")


@pytest.fixture
def publishers(monkeypatch, tmp_path):
    calls, overrides = [], {}
    for provider in PROVIDERS:
        monkeypatch.delenv(data_providers.env_name(provider), raising=False)
    monkeypatch.setattr(http, "sleep", lambda seconds: None)

    def request(session, method, url, **kwargs):
        provider = data_providers.provider_for_url(url)
        calls.append(provider)
        assert data_providers.enabled(provider, tmp_path), url
        path = urlsplit(url).path
        response = requests.Response()
        response.url = url
        response.status_code, payload = (
            overrides[path]() if path in overrides else (200, publisher_response(path))
        )
        response.raw = BytesIO(json.dumps(payload).encode())
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    return calls, overrides


def run_cli(monkeypatch, capsys, tmp_path, *sections):
    reports = []

    def collect(**kwargs):
        report = research_sync.collect_research(tmp_path, today=TODAY, **kwargs)
        reports.append(report)
        return report

    monkeypatch.setattr(sync_research, "collect_research", collect)
    argv = [arg for section in sections for arg in ("--section", section)]
    exit_code = sync_research.main(argv)
    (report,) = reports
    assert ast.literal_eval(capsys.readouterr().out) == report
    health = json.loads((tmp_path / "state/crypto_research_health.json").read_text())
    assert health["latest_run"] == report
    return report, health, exit_code


def test_default_permissions_allow_collection_and_skip_coingecko(
    monkeypatch, capsys, tmp_path, publishers
):
    calls, _ = publishers
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path)
    assert report["status"] == "ok"
    assert exit_code == 0
    assert report["errors"] == {}
    assert report["groups"]["assets"] == "disabled"
    assert set(report["skips"]) == {"coingecko"}
    assert set(report["feeds"]) == {"network", "perps", "defi", "stablecoins"}
    assert report["feeds"] == health["feeds"]
    assert set(calls) == PROVIDERS - {"coingecko"}


@pytest.mark.parametrize("disable_during_collection", [False, True])
def test_middle_provider_skip_keeps_independent_results(
    monkeypatch, capsys, tmp_path, publishers, disable_during_collection
):
    calls, _ = publishers
    if disable_during_collection:
        original_get = research_sync.Client.get

        def get(client, host, path, *args, **kwargs):
            if path == "/charts/difficulty":
                data_providers.set_override("blockchain_com", False, tmp_path)
            return original_get(client, host, path, *args, **kwargs)

        monkeypatch.setattr(research_sync.Client, "get", get)
    else:
        data_providers.set_override("blockchain_com", False, tmp_path)

    report, _, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert report["status"] == "ok"
    assert exit_code == 0
    assert report["errors"] == {}
    assert set(report["skips"]) == {"blockchain_com"}
    assert set(calls) == NETWORK_PROVIDERS - {"blockchain_com"}
    with storage.for_root(tmp_path).database_for(DB).read() as con:
        assert {
            row[0]
            for row in con.execute(
                "SELECT DISTINCT metric FROM crypto_research_daily"
            ).fetchall()
        } == {"transactions", "burn", "eth_volume", "staked"}


def test_invalid_persisted_settings_block_collection(
    monkeypatch, capsys, tmp_path, publishers
):
    calls, _ = publishers
    settings = tmp_path / data_providers.SETTINGS
    settings.parent.mkdir(exist_ok=True)
    settings.write_text('{"coin_metrics": "true"}')
    monkeypatch.setenv(data_providers.env_name("coin_metrics"), "true")

    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path)
    assert report["status"] == health["status"] == "invalid_settings"
    assert exit_code == 1
    assert report["errors"] == {"Provider settings": data_providers.SETTINGS_ERROR}
    assert report["feeds"] == report["skips"] == {}
    assert calls == []
    assert settings.read_text() == '{"coin_metrics": "true"}'


@pytest.mark.parametrize(
    "status_code, kind", [(503, "provider_failure"), (200, "incomplete")]
)
def test_enabled_provider_problem_is_reported_and_clears_on_retry(
    monkeypatch, capsys, tmp_path, publishers, status_code, kind
):
    calls, responses = publishers
    responses["/eth/v1/beacon/headers/finalized"] = lambda: (
        status_code,
        publisher_response("/eth/v1/beacon/headers/finalized"),
    )
    if kind == "incomplete":
        # A stale finalized epoch returns a valid response without a usable observation.
        responses["/eth/v1/beacon/headers/finalized"] = lambda: (
            200,
            {"data": {"header": {"message": {"slot": 32}}}},
        )

    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert report["status"] == "partial"
    assert exit_code == 1
    assert report["error_kinds"] == {"PublicNode Ethereum staking": kind}
    assert health["errors"][0]["kind"] == kind
    assert report["skips"] == {}
    assert set(calls) == NETWORK_PROVIDERS
    assert report["feeds"]["network"]["records"] > 0
    assert health["group_errors"]["network"] == report["errors"]

    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "assets")
    assert report["status"] == "skipped"
    assert exit_code == 0
    assert report["errors"] == {}
    assert health["status"] == "partial"
    assert health["errors"][0]["kind"] == kind
    assert "PublicNode Ethereum staking" in health["group_errors"]["network"]
    assert health["feeds"]["network"]["records"] > 0

    responses.clear()
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert report["status"] == "ok"
    assert exit_code == 0
    assert report["errors"] == health["group_errors"]["network"] == {}


def research_diagnostics(root):
    return next(
        source
        for source in source_status.build(root, include_freshness=False)["sources"]
        if source["id"] == "crypto_research"
    )


def test_defi_success_preserves_network_failure_until_network_recovers(
    monkeypatch, capsys, tmp_path, publishers
):
    _, responses = publishers
    config = tmp_path / CONFIG
    config.parent.mkdir()
    config.write_text(json.dumps(collection_config()))
    original = research_sync.Client.get

    def get(client, host, path, *args, **kwargs):
        if data_providers.provider_for_url(host + path) in NETWORK_PROVIDERS:
            raise requests.ConnectionError("Network publisher unavailable")
        return original(client, host, path, *args, **kwargs)

    monkeypatch.setattr(research_sync.Client, "get", get)
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert report["groups"] == {"network": "failed"}
    assert exit_code == 1
    assert health["status"] == "failed"
    expected = health["errors"]

    # Exercise upgrades from a summary written before per-group error kinds were kept.
    health.pop("group_issues")
    (tmp_path / "state/crypto_research_health.json").write_text(json.dumps(health))
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "defi")
    assert report["status"] == "ok"
    assert exit_code == 0
    assert report["errors"] == {}
    assert health["status"] == "partial"
    assert health["errors"] == expected
    diagnostics = research_diagnostics(tmp_path)
    assert diagnostics["details"] == health
    assert diagnostics["health"] == "partial"

    # A scheduler command failure remains in its job history after a manual repair.
    started = datetime.fromisoformat(health["generated_at"]) - timedelta(minutes=5)
    job = "crypto/sync_research.py"
    (tmp_path / source_status.SYNC_STATUS).write_text(
        json.dumps(
            {
                "step_details": {
                    job: {
                        "status": "failed",
                        "started_at": started.isoformat(),
                        "finished_at": (started + timedelta(minutes=1)).isoformat(),
                    }
                }
            }
        )
    )
    monkeypatch.setattr(research_sync.Client, "get", original)
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    # NVT was skipped because the fixture has no matching market cap.
    assert exit_code == 0
    assert report["status"] == "ok"
    assert health["status"] == "partial"
    assert set(health["group_errors"]["network"]) == {"Blockchain.com Bitcoin nvt"}

    catalog = publisher_response("/v4/catalog/asset-metrics")
    catalog["data"].append(
        {
            "metric": "CapMrktCurUSD",
            "frequencies": [{"frequency": "1d", "assets": ["btc"]}],
        }
    )
    responses["/v4/catalog/asset-metrics"] = lambda: (200, catalog)
    responses["/v4/timeseries/asset-metrics"] = lambda: (
        200,
        {"data": [{"time": OBSERVED, "TxCnt": "23", "CapMrktCurUSD": "100"}]},
    )
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert exit_code == 0
    assert report["status"] == health["status"] == "ok"
    assert health["errors"] == []
    diagnostics = research_diagnostics(tmp_path)
    assert diagnostics["last_failure"]["step"] == job
    assert diagnostics["health"] not in {"partial", "failed"}
    assert diagnostics["details"] == health


def test_disabled_endpoint_is_inapplicable_until_reenabled(
    monkeypatch, capsys, tmp_path, publishers
):
    calls, responses = publishers
    path = "/eth/v1/beacon/headers/finalized"
    responses[path] = lambda: (503, {})
    _, failed, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert exit_code == 1
    assert failed["status"] == "partial"

    data_providers.set_override("publicnode", False, tmp_path)
    calls.clear()
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert exit_code == 0
    assert report["status"] == health["status"] == "ok"
    assert "publicnode" in report["skips"]
    assert "publicnode" not in calls
    assert "publicnode" in health["skips"]
    assert health["errors"] == []
    assert health["group_errors"]["network"] == {}

    data_providers.set_override("publicnode", True, tmp_path)
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "defi")
    assert exit_code == 0
    assert report["status"] == "ok"
    assert health["status"] == "partial"
    assert health["errors"] == failed["errors"]

    del responses[path]
    _, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert exit_code == 0
    assert health["status"] == "ok"
    assert health["errors"] == []


def test_enabled_empty_work_is_incomplete(monkeypatch, capsys, tmp_path, publishers):
    _, responses = publishers
    for provider in NETWORK_PROVIDERS - {"publicnode"}:
        data_providers.set_override(provider, False, tmp_path)
    responses["/eth/v1/beacon/headers/finalized"] = lambda: (
        200,
        {"data": {"header": {"message": {"slot": 32}}}},
    )
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert exit_code == 1
    assert report["groups"] == {"network": "incomplete"}
    assert report["status"] == health["status"] == "incomplete"
    assert health["errors"][0]["kind"] == "incomplete"


def test_all_providers_disabled_is_a_clean_skip(
    monkeypatch, capsys, tmp_path, publishers
):
    calls, _ = publishers
    for provider in PROVIDERS:
        data_providers.set_override(provider, False, tmp_path)
    report, health, exit_code = run_cli(monkeypatch, capsys, tmp_path)
    assert report["status"] == "skipped"
    assert set(report["groups"].values()) == {"disabled"}
    assert health["status"] == "disabled"
    assert exit_code == 0
    assert set(report["skips"]) == PROVIDERS
    assert report["errors"] == report["feeds"] == {}
    assert calls == []


def test_group_exception_surfaces_in_returned_errors(
    monkeypatch, capsys, tmp_path, publishers
):
    original_collect = research_sync.collect_group

    def collect(name, *args):
        if name == "assets":
            raise RuntimeError("could not start collection")
        return original_collect(name, *args)

    monkeypatch.setattr(research_sync, "collect_group", collect)
    report, _, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network", "assets")
    assert report["status"] == "partial"
    assert exit_code == 1
    assert report["errors"] == {"assets": "could not start collection"}
    assert report["error_kinds"] == {"assets": "collection_failure"}
    assert set(report["feeds"]) == {"network"}


def stored_research(root):
    with storage.for_root(root).database_for(DB).read() as con:
        return (
            dict(
                ((section, entity), (label, kind, description))
                for section, entity, label, kind, description in con.execute(
                    "SELECT * FROM crypto_research_entities"
                ).fetchall()
            ),
            dict(
                ((section, entity, metric, day.isoformat()), value)
                for section, entity, metric, day, value in con.execute(
                    "SELECT * FROM crypto_research_daily"
                ).fetchall()
            ),
        )


@pytest.mark.parametrize("bad_field", ["price", "pegMechanism"])
def test_rejected_stablecoin_responses_leave_no_partial_revisions(
    monkeypatch, capsys, tmp_path, publishers, bad_field
):
    _, responses = publishers
    (tether,) = publisher_response("/stablecoins")["peggedAssets"]
    tether.update(price=1.0025, circulating={"peggedUSD": 100}, pegMechanism="fiat")
    responses["/stablecoins"] = lambda: (200, {"peggedAssets": [tether]})
    assert run_cli(monkeypatch, capsys, tmp_path, "stablecoins")[2] == 0
    entities_before, points_before = stored_research(tmp_path)

    revised = dict(tether, circulating={"peggedUSD": 900}, price=0.99)
    new = dict(revised, id="999", name="New", symbol="NEW", gecko_id="new")
    bad = dict(revised, id="998", **{bad_field: ["invalid"]})
    responses["/stablecoins"] = lambda: (200, {"peggedAssets": [revised, new, bad]})
    responses["/stablecoincharts/all"] = lambda: (
        200,
        [
            {"date": OBSERVED, "totalCirculating": {"peggedUSD": 900}},
            {"date": "2025-01-01", "totalCirculating": {"peggedUSD": 500}},
            {"date": "invalid", "totalCirculating": {"peggedUSD": 1}},
        ],
    )
    responses["/stablecoinprices"] = lambda: (
        200,
        [
            {"date": OBSERVED, "prices": {"tether": 0.99}},
            {"date": "2025-01-01", "prices": {"tether": "invalid"}},
        ],
    )
    responses["/stablecoincharts/Ethereum"] = lambda: (
        200,
        [{"date": OBSERVED, "totalCirculating": {"peggedUSD": 20}}],
    )

    report, health, exit_code = run_cli(
        monkeypatch, capsys, tmp_path, "stablecoins", "network"
    )
    assert exit_code == 1
    assert report["status"] == "partial"
    assert report["skips"] == {}
    errors = {
        "DefiLlama stablecoin snapshots",
        "DefiLlama global stablecoin history",
        "DefiLlama historical stablecoin prices",
    }
    errors.update(
        f"DefiLlama {label} supply" for label in research_sync.STABLES.values()
    )
    assert report["error_kinds"] == dict.fromkeys(errors, "provider_failure")
    assert health["group_errors"]["stablecoins"] == report["errors"]
    assert set(report["feeds"]) == {"stablecoins", "network"}
    entities, points = stored_research(tmp_path)
    assert {
        key: value for key, value in entities.items() if key[0] == "stablecoins"
    } == entities_before
    assert {key: value for key, value in points.items() if key[0] == "stablecoins"} == {
        **points_before,
        ("stablecoins", "chain:Ethereum", "supply", OBSERVED): 20,
    }
    assert points["stablecoins", "coin:1", "snapshot_supply", TODAY.isoformat()] == 100
    assert points[
        "stablecoins", "coin:1", "snapshot_peg", TODAY.isoformat()
    ] == pytest.approx(25)

    responses["/stablecoins"] = lambda: (200, {"peggedAssets": [revised]})
    del responses["/stablecoincharts/all"], responses["/stablecoinprices"]
    report, health, exit_code = run_cli(
        monkeypatch, capsys, tmp_path, "stablecoins", "network"
    )
    assert exit_code == 0
    assert report["errors"] == health["group_errors"]["stablecoins"] == {}
    clean_root = tmp_path / "clean"
    clean = research_sync.collect_research(
        clean_root, sections=("stablecoins", "network"), today=TODAY
    )
    assert clean["feeds"] == report["feeds"]
    assert stored_research(tmp_path) == stored_research(clean_root)


def test_independent_network_endpoints_publish_after_sibling_failure(
    monkeypatch, capsys, tmp_path, publishers
):
    _, responses = publishers
    data_providers.set_override("coin_metrics", False, tmp_path)
    responses["/charts/estimated-transaction-volume"] = lambda: (
        200,
        {
            "values": [
                {"x": TIMESTAMP, "y": 2},
                {"x": TIMESTAMP - 86400, "y": "invalid"},
            ]
        },
    )
    responses["/ethereum/blocks"] = lambda: (
        200,
        {
            "data": [
                {"date": OBSERVED, "sum(burned_total)": 10**18},
                {"date": "2025-01-01", "sum(burned_total)": "invalid"},
            ]
        },
    )
    report, _, exit_code = run_cli(monkeypatch, capsys, tmp_path, "network")
    assert exit_code == 1
    assert report["status"] == "partial"
    assert report["error_kinds"] == {
        "Blockchain.com Bitcoin volume": "provider_failure",
        "Blockchair Ethereum burn": "provider_failure",
    }
    assert set(report["skips"]) == {"coin_metrics"}
    _, points = stored_research(tmp_path)
    assert {key[2] for key in points} == {"difficulty", "eth_volume", "staked"}
    assert (
        read_research(tmp_path, "network", metric="difficulty")["series"][0]["id"]
        == "btc"
    )
    assert (
        read_research(tmp_path, "network", metric="eth_volume")["series"][0]["id"]
        == "eth"
    )


def test_stablecoin_history_keeps_existing_metadata_when_snapshot_fails(
    monkeypatch, capsys, tmp_path, publishers
):
    _, responses = publishers
    (tether,) = publisher_response("/stablecoins")["peggedAssets"]
    tether["pegMechanism"] = "fiat"
    responses["/stablecoins"] = lambda: (200, {"peggedAssets": [tether]})
    assert run_cli(monkeypatch, capsys, tmp_path, "stablecoins")[2] == 0

    tether.update(price="invalid", pegMechanism="rejected")
    responses["/stablecoincharts/all"] = lambda: (
        200,
        [{"date": OBSERVED, "totalCirculating": {"peggedUSD": 20}}],
    )
    report, _, exit_code = run_cli(monkeypatch, capsys, tmp_path, "stablecoins")
    assert exit_code == 1
    assert report["error_kinds"] == {
        "DefiLlama stablecoin snapshots": "provider_failure",
    }
    entities, points = stored_research(tmp_path)
    assert entities["stablecoins", "coin:1"] == ("Tether (USDT)", "Stablecoin", "fiat")
    assert points["stablecoins", "coin:1", "supply", OBSERVED] == 20
    assert points["stablecoins", "coin:1", "dominance", OBSERVED] == 100


def test_defi_rankings_failure_keeps_validated_totals_for_dependent_feeds(
    monkeypatch, capsys, tmp_path, publishers
):
    _, responses = publishers
    responses["/protocols"] = lambda: (
        200,
        [
            {"slug": "rejected", "name": "Rejected", "tvl": 9},
            {"slug": "broken", "name": "Broken", "tvl": "invalid"},
        ],
    )
    responses["/v2/historicalChainTvl/Ethereum"] = lambda: (
        200,
        [{"date": OBSERVED, "tvl": 6}],
    )
    report, _, exit_code = run_cli(monkeypatch, capsys, tmp_path, "defi")
    assert exit_code == 1
    assert report["error_kinds"] == {
        "DefiLlama protocol TVL rankings": "provider_failure",
    }
    entities, points = stored_research(tmp_path)
    assert all(
        key[1] not in {"protocol:rejected", "protocol:broken"} for key in entities
    )
    assert all(key[1] not in {"protocol:rejected", "protocol:broken"} for key in points)
    assert points["defi", "all", "tvl", OBSERVED] == 10
    assert points["defi", "chain:Ethereum", "rank_tvl", TODAY.isoformat()] == 10
    assert points["defi", "chain:Ethereum", "tvl_share", OBSERVED] == 60


@pytest.mark.parametrize("malformed", [False, True])
def test_coingecko_history_acceptance_with_overlapping_snapshot(
    monkeypatch, capsys, tmp_path, publishers, malformed
):
    _, responses = publishers
    data_providers.set_override("coingecko", True, tmp_path)
    responses["/api/v3/coins/markets"] = lambda: (
        200,
        [{"id": "hyperliquid", "market_cap": 10, "last_updated": OBSERVED}],
    )
    history = [[TIMESTAMP * 1000, 20]]
    if malformed:
        history.append(["invalid", 30])
    responses["/api/v3/coins/hyperliquid/market_chart"] = lambda: (
        200,
        {"market_caps": history},
    )
    responses["/api/v3/coins/solana/market_chart"] = lambda: (
        200,
        {"market_caps": [[TIMESTAMP * 1000, 40]]},
    )
    for coin in ("bitcoin", "ethereum"):
        responses[f"/api/v3/coins/{coin}"] = lambda: (200, {"categories": ["Layer 1"]})

    report, _, exit_code = run_cli(monkeypatch, capsys, tmp_path, "assets")
    assert exit_code == int(malformed)
    assert report["error_kinds"] == (
        {"CoinGecko HYPE market cap history": "provider_failure"} if malformed else {}
    )
    entities, points = stored_research(tmp_path)
    assert entities["assets", "btc"][2] == "Layer 1"
    assert points["assets", "hype", "market_cap", OBSERVED] == (10 if malformed else 20)
    assert points["assets", "sol", "market_cap", OBSERVED] == 40
