from backend.common.paths import CHECKOUT
from backend.markets.instruments import FUTURES
from backend.markets.options.analytics.formulas import point_value, price_magnifier
from backend.markets.options.analytics.service import AnalyticsSettings
from backend.markets.options.config import read_config
from backend.markets.options.research_chain import (
    collection_config,
    listing_terms,
)
from backend.markets.pricing.ibkr_futures import require_source


def test_grain_collection_and_analytics_share_quoted_terms():
    source, _ = require_source(CHECKOUT)
    options = read_config(CHECKOUT)
    wheat = FUTURES["ZW"]

    assert source["products"]["ZW"]["multiplier"] == wheat.multiplier == 5000
    assert options["underlyings"]["ZW"]["option_trading_classes"] == ["OZW"]
    assert options["underlyings"]["ZW"]["session_rollover_hour_et"] == 20
    assert AnalyticsSettings.from_config(options, "ZW").session_close == "14:20"
    value_per_cent = point_value(wheat.multiplier, price_magnifier({}, "ZW"))
    assert value_per_cent * wheat.tick_size == 12.50
    assert value_per_cent * wheat.options.tick_size == 6.25
    assert price_magnifier({"priceMagnifier": 10}, "ZW") == 10


def test_default_analytics_symbol_loads_its_product_overrides():
    config = {
        "analytics": {"symbol": "ZW"},
        "underlyings": {"ZW": {"analytics": {"volume_lookback": 10}}},
    }
    default = AnalyticsSettings.from_config(config)
    assert default == AnalyticsSettings.from_config(config, "ZW")
    assert default.session_close == "14:20"
    assert default.volume_lookback == 10
    assert AnalyticsSettings.from_config(config, "CL").volume_lookback == 20


def test_broker_mappings_keep_their_own_ids_and_resolve_canonical_terms():
    source, _ = require_source(CHECKOUT)
    config = collection_config(CHECKOUT)

    assert source["products"]["SR3"]["symbol"] == "SOFR3"
    assert source["products"]["SR3"]["trading_class"] == "SR3"
    assert source["products"]["SO3"]["currency"] == "GBP"
    micro = listing_terms(config["ibkr"]["futures"]["MCL"]["MCO"])
    assert (micro.multiplier, micro.exercise_style, micro.settlement) == (
        100,
        "european",
        "cash",
    )

    spx_am = listing_terms(config["ibkr"]["equities"]["spx-index"]["SPX"])
    saxo = next(
        binding
        for binding in config["saxo"]["sim_bindings"]
        if binding["root_id"] == 120
    )
    assert listing_terms(saxo["terms"]) == spx_am
    assert spx_am.deliverable == "opening-settlement-value"


def test_equity_index_weeklies_are_european_while_quarterlies_stay_american():
    # CME Rule 358A01.G: only quarterly options can be exercised before expiration.
    for product, quarterly, weeklies in (
        ("ES", "ES", ("EW", "EW1", "EW4")),
        ("NQ", "NQ", ("QNE", "QN1", "QN4")),
    ):
        options = FUTURES[product].options
        assert options.exercise_style_of(quarterly) == "american"
        assert {options.exercise_style_of(series) for series in weeklies} == {
            "european"
        }
        assert options.exercise_style_of("E4A") is None  # unregistered weekday class


def test_option_catalog_labels_the_exercise_style_of_each_trading_class():
    underlyings = read_config(CHECKOUT)["underlyings"]
    styles = {product: spec["exercise_styles"] for product, spec in underlyings.items()}

    assert (styles["ES"]["ES"], styles["ES"]["EW3"]) == ("American", "European")
    assert (styles["NG"]["ON"], styles["NG"]["LNE"]) == ("American", "European")
    assert styles["CL"]["LO"] == styles["CL"]["XL3"] == "American"
    assert styles["MCL"]["MCO"] == styles["MCL"]["MW2"] == "European"
    assert "E4A" not in styles["ES"]
