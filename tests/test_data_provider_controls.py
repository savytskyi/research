"""Provider switches operate at collection boundaries and leave saved data intact."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from unittest.mock import Mock

import pytest

from backend.common import data_providers as providers
from backend.common.http import get
from backend.markets.crypto.http import PublicApi
from backend.markets.equities.providers import Yahoo, Unavailable
from backend.markets.options.ibkr import IbkrGateway
from backend.orchestration.provider_settings import summary
from scripts import sync_options


def test_catalog_and_environment_bindings():
    root = providers.CHECKOUT
    examples = {
        key: value
        for line in (root / ".env.example").read_text().splitlines()
        if line.startswith("# DATA_SOURCE_")
        for key, _, value in [line.removeprefix("# ").partition("=")]
    }
    sources = json.loads((root / "config/data_sources.json").read_text())["sources"]
    # Internal jobs use retained inputs and have no external provider switch.
    assert {row["id"] for row in sources} - providers.scheduled_providers().keys() == {
        "event_reactions",
        "release_date_audit",
    }
    assert examples.keys() <= {providers.env_name(key) for key in providers.registry()}
    for key, row in providers.registry().items():
        expected = row.get("default_enabled", True)
        if key in {"fred", "alfred"}:
            assert not row["credentials"] and not row["sources"]
            assert providers.env_name(key) not in examples
        elif providers.env_name(key) in examples:
            assert examples[providers.env_name(key)] == str(expected).lower()
        assert row["datasets"]
        assert providers.switch(key, {}, {}) == (expected, "default")


@pytest.mark.parametrize(
    "provider",
    [
        "aisstream",
        "coingecko",
        "eurocontrol",
        "finra",
        "ice",
        "mysteel",
        "portwatch",
        "ppac",
        "deribit",
        "yahoo",
    ],
)
def test_permission_dependent_sources_are_off_until_individually_enabled(provider):
    env = {providers.env_name(provider): "on"}
    assert providers.switch(provider, {}, {}) == (False, "default")
    assert providers.switch(provider, {}, env) == (True, "environment")
    assert providers.switch(provider, {provider: False}, env) == (False, "saved")
    assert providers.switch(provider, {provider: True}, {}) == (True, "saved")


@pytest.mark.parametrize(
    "provider",
    [
        "aramco",
        "binance",
        "blockchain_com",
        "blockchair",
        "coin_metrics",
        "comtrade",
        "defillama",
        "cpc_pipeline",
        "dydx",
        "energy_institute",
        "entsog",
        "eog",
        "gacc",
        "hyperliquid",
        "india_dgcis",
        "iraq_somo",
        "jodi",
        "kraken",
        "libya_noc",
        "nbs_china",
        "polymarket",
        "qatar_caa",
        "saudi_moe",
    ],
)
def test_existing_collection_defaults_are_preserved(provider):
    assert providers.switch(provider, {}, {}) == (True, "default")


@pytest.mark.parametrize(
    "provider", ["eia", "noaa", "cftc", "ibkr", "fmp", "baker_hughes", "opec", "ism"]
)
def test_open_credential_and_manual_sources_remain_available(provider):
    assert providers.switch(provider, {}, {}) == (True, "default")


@pytest.mark.integration
def test_saved_settings_override_environment_and_retain_history(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("DATA_SOURCE_EIA_ENABLED=false\n")
    assert not providers.enabled("eia", tmp_path)
    monkeypatch.setenv("DATA_SOURCE_EIA_ENABLED", "true")
    assert providers.enabled("eia", tmp_path)
    original_history = tmp_path / "data/sample.csv"
    original_history.parent.mkdir()
    original_history.write_text("period,value\n2026-01,75\n")
    providers.set_override("eia", False, tmp_path)
    assert (tmp_path / providers.SETTINGS).stat().st_mode & 0o777 == 0o644
    assert not providers.enabled("eia", tmp_path)
    assert "eia_weekly" in providers.disabled_sources(tmp_path)
    assert original_history.read_text() == "period,value\n2026-01,75\n"
    providers.set_override("eia", None, tmp_path)
    assert providers.enabled("eia", tmp_path)


@pytest.mark.parametrize(
    "damaged",
    [b'{"eia":', b'{"eia": "false"}', b"[]", b"\xff", b'{"eia": false, "eia": true}'],
)
def test_corrupt_settings_deny_collection_and_preserve_operator_file(
    tmp_path, monkeypatch, damaged
):
    monkeypatch.setenv(providers.env_name("eia"), "true")
    providers.set_override("eia", False, tmp_path)
    settings = tmp_path / providers.SETTINGS
    settings.write_bytes(damaged)

    assert not providers.enabled("eia", tmp_path)
    assert not providers.enabled("ibkr", tmp_path)
    assert "eia_weekly" in providers.disabled_sources(tmp_path)
    with pytest.raises(providers.ProviderDisabled, match="settings are invalid"):
        providers.collection_url("https://api.eia.gov/v2/petroleum/", root=tmp_path)
    rows = summary(tmp_path)
    assert rows and all(
        not row["enabled"] and row["basis"] == "settings_unavailable" for row in rows
    )
    with pytest.raises(providers.ProviderSettingsError, match="settings are invalid"):
        providers.set_override("eia", True, tmp_path)
    assert settings.read_bytes() == damaged

    replacement = tmp_path / "verified.json"
    replacement.write_bytes(damaged)
    with pytest.raises(providers.ProviderSettingsError, match="readable JSON object"):
        providers.restore_overrides(replacement, tmp_path)
    assert settings.read_bytes() == damaged

    replacement.write_text('{"eia": false, "ibkr": true}')
    providers.restore_overrides(replacement, tmp_path)
    assert not providers.enabled("eia", tmp_path)
    assert providers.enabled("ibkr", tmp_path)
    providers.set_override("ibkr", False, tmp_path)
    with pytest.raises(providers.ProviderSettingsError, match="do not need recovery"):
        providers.restore_overrides(replacement, tmp_path)
    assert providers.overrides(tmp_path) == {"eia": False, "ibkr": False}


@pytest.mark.integration
def test_concurrent_settings_updates_preserve_overrides_and_publish_valid_snapshots(
    tmp_path,
):
    providers.set_override("eia", False, tmp_path)
    start = Barrier(3)

    def update(provider):
        start.wait(timeout=5)
        for value in (True, False) * 10:
            providers.set_override(provider, value, tmp_path)

    with ThreadPoolExecutor(max_workers=2) as executor:
        writes = [executor.submit(update, provider) for provider in ("ibkr", "ice")]
        start.wait(timeout=5)
        while not all(write.done() for write in writes):
            assert providers.overrides(tmp_path)["eia"] is False
        for write in writes:
            write.result()
    assert providers.overrides(tmp_path) == {"eia": False, "ibkr": False, "ice": False}


@pytest.mark.parametrize(
    "provider,url",
    [
        ("eia", "https://api.eia.gov/v2/petroleum/"),
        ("fmp", "https://financialmodelingprep.com/stable/economic-calendar"),
        ("ice", "https://www.ice.com/publicdocs/futures/"),
        ("eurostat", "https://ec.europa.eu/eurostat/api/data/"),
    ],
)
def test_shared_http_stops_before_transport(monkeypatch, provider, url):
    monkeypatch.setenv(providers.env_name(provider), "off")
    session = Mock()
    with pytest.raises(providers.ProviderDisabled, match=provider):
        get(url, session=session)
    session.get.assert_not_called()


def test_equity_crypto_and_broker_transports(monkeypatch):
    for provider in ("yahoo", "kraken", "ibkr"):
        monkeypatch.setenv(providers.env_name(provider), "0")
    http = Mock()
    feed = Yahoo(http=http)
    with pytest.raises(Unavailable, match="yahoo"):
        feed.json("https://query1.finance.yahoo.com/v8/finance/chart/QQQ", {})
    http.assert_not_called()
    session = Mock()
    crypto = PublicApi(session, {"public": 0.1})
    with pytest.raises(providers.ProviderDisabled, match="kraken"):
        crypto.query("https://api.kraken.com/0/public/OHLC")
    session.request.assert_not_called()
    with pytest.raises(providers.ProviderDisabled, match="ibkr"):
        IbkrGateway({}).connect()


def test_disabled_options_manual_command_does_not_open_storage(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_IBKR_ENABLED", "false")
    load = Mock(side_effect=AssertionError("must exit before loading configuration"))
    monkeypatch.setattr(sync_options, "load_config", load)
    assert sync_options.main(["--job", "snapshot"]) == 21
    load.assert_not_called()


@pytest.mark.integration
def test_provider_settings_only_return_credential_presence(tmp_path):
    token = "test-provider-token"
    (tmp_path / ".env").write_text(f"EIA_API_KEY={token}\n")
    report = tmp_path / "reports/source_status.json"
    report.parent.mkdir()
    report.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "id": "eia_weekly",
                        "health": "failed",
                        "last_failure": {"reason": f"provider rejected {token}"},
                    }
                ]
            }
        )
    )
    result = summary(tmp_path)
    eia = next(row for row in result if row["id"] == "eia")
    assert eia["credentials"] == [
        {"name": "EIA_API_KEY", "configured": True, "optional": False}
    ]
    assert eia["sources"][0]["error"] == "provider rejected ***"
    assert token not in json.dumps(result)


@pytest.mark.parametrize(
    "host", ["api.stlouisfed.org", "fred.stlouisfed.org", "alfred.stlouisfed.org"]
)
def test_retired_hosts_cannot_be_reenabled_by_old_provider_configuration(
    monkeypatch, host
):
    monkeypatch.setenv("DATA_SOURCE_FRED_ENABLED", "true")
    monkeypatch.setenv("DATA_SOURCE_ALFRED_ENABLED", "true")
    session = Mock()
    with pytest.raises(ValueError, match="collection is retired"):
        get(f"https://{host}/", provider="fmp", session=session)
    session.get.assert_not_called()


def test_provider_inventory_covers_collection_bindings_and_guide():
    import re
    from urllib.parse import urlsplit

    root = providers.CHECKOUT
    collection = json.loads((root / "config/data_sources.json").read_text())
    rows = providers.registry()
    sources = {source["id"] for source in collection["sources"]}
    documented = re.findall(
        r"^### (\w+) — ",
        (root / "docs/provider-reference.md").read_text(),
        re.MULTILINE,
    )
    assert sorted(documented) == sorted(rows)
    for source in collection["sources"]:
        for field in ("access_providers", "required_providers"):
            assert set(source.get(field, ())) <= rows.keys(), (source["id"], field)
            assert all(
                not rows[key].get("metadata_only") for key in source.get(field, ())
            )
    for key, row in rows.items():
        assert set(row.get("related_sources", ())) <= sources, key
        for field in ("official", "terms"):
            if row.get(field):
                url = urlsplit(row[field])
                assert url.scheme == "https" and url.hostname, key
        if row["classification"] not in {"UNKNOWN", "NOT_APPLICABLE"}:
            assert row["terms"] and row["license_note"], key
    for key in ("ice", "mysteel", "finra"):
        assert rows[key]["contact"].startswith(("https://", "mailto:")), key
    assert {"anthropic", "fred", "alfred", "opra"} <= rows.keys()


@pytest.mark.parametrize(
    "key",
    ["fred", "alfred", "anthropic", "apple_ir", "un_m49", "pr_newswire"],
)
def test_inventory_only_records_have_no_collection_switch(key):
    assert providers.switch(key, {key: True}, {providers.env_name(key): "true"}) == (
        False,
        "default",
    )
    with pytest.raises(ValueError, match="Choose a known provider"):
        providers.set_override(key, True)


def test_yahoo_switch_alone_cannot_start_direct_transport(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_YAHOO_ENABLED", "true")
    monkeypatch.setenv("EQUITIES_YAHOO_PERMISSION_REF", "  ")
    http = Mock()
    with pytest.raises(Unavailable, match="permission reference"):
        Yahoo(http=http).json(
            "https://query1.finance.yahoo.com/v8/finance/chart/TEST", {}
        )
    http.assert_not_called()


@pytest.mark.integration
def test_imf_full_snapshot_requires_permission_and_dataset_selection(
    tmp_path, monkeypatch
):
    from backend.markets.macro_market.sync import sync

    monkeypatch.setenv("DATA_SOURCE_IMF_ENABLED", "true")
    monkeypatch.setenv("IMF_MACRO_ALLOWED_DATASETS", "imf_real_gdp")
    monkeypatch.setenv("IMF_MACRO_PERMISSION_REF", " ")
    request = Mock(side_effect=ValueError("offline"))
    datasets = ["imf_real_gdp", "imf_commodity_prices"]
    sync(tmp_path, datasets, request=request)
    request.assert_not_called()
    monkeypatch.setenv("IMF_MACRO_PERMISSION_REF", "test permission")
    sync(tmp_path, datasets, request=request)
    request.assert_called_once()
    assert "/QNEA/" in request.call_args.args[0]
    assert "test permission" not in str(request.call_args)


def test_reference_status_and_use_classifications():
    rows = providers.registry()
    fields = {
        "automation",
        "personal",
        "trading",
        "display",
        "calculations",
        "internal",
        "retention",
        "raw",
        "derived",
        "paid",
        "source",
    }
    for key, row in rows.items():
        assert set(row["rights"]) == fields, key
        if "restricted" in row["rights"].values():
            assert row.get("terms") and row.get("license_note"), key
        if row["status"] == "reference":
            assert set(row["rights"].values()) == {"N/A"}, key
            assert row["metadata_only"] and not row["sources"], key
    assert rows["dma"]["status"] == "manual"
    assert rows["dma"]["rights"]["retention"] == "unknown"
    assert rows["eu_sanctions"]["status"] == "optional"
    assert rows["eu_sanctions"]["rights"]["automation"] == "unknown"
    assert rows["eu_sanctions"]["rights"]["retention"] == "conditional"
    assert rows["jodi"]["rights"]["automation"] == "unknown"
    assert rows["gie"]["rights"]["automation"] == "conditional"
    assert rows["portwatch"]["rights"]["automation"] == "restricted"
    # Public display and automation have separate evidence.
    assert rows["ice"]["classification"] == "PROHIBITED_WITHOUT_GRANT"
    assert rows["ice"]["rights"]["automation"] == "restricted"
    assert rows["deribit"]["rights"]["automation"] == "restricted"
    assert rows["deribit"]["rights"]["source"] == "independent"
    assert rows["entsog"]["rights"]["retention"] == "conditional"


def test_deribit_is_required_for_crypto_options_even_when_kraken_is_on(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DATA_SOURCE_KRAKEN_ENABLED", "true")
    monkeypatch.setenv("DATA_SOURCE_DERIBIT_ENABLED", "false")
    disabled = providers.disabled_sources(tmp_path)
    assert "crypto_options" in disabled
    assert "kraken" not in disabled
