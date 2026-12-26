"""Explicit inclusion policy for every relevant normalized dashboard series."""

PRIMARY_PRODUCTS = {
    "crude",
    "crude_and_condensate",
    "total_liquids",
    "total_petroleum_products",
    "gasoline",
    "diesel_gasoil",
    "jet_kerosene",
    "fuel_oil",
}
OFFICIAL = {
    "ANP",
    "SODIR",
    "NSTA",
    "Statistics Canada",
    "DESNZ",
    "NBS",
    "PPAC",
    "METI",
    "Australian Petroleum Statistics",
}


def policy(s):
    source, metric, product = s["source"], s["metric"], s["product"]
    frequency = s["frequency"]
    scope = s.get("scope", "")
    if metric == "price":
        return dict(excluded="Outright prices never enter fundamental assessments")
    if source in ("CFTC", "ICE"):
        return dict(
            excluded="Positioning net/OI is integrated separately, with exact same-date denominator"
        )
    if s.get("commodity") == "weather":
        return dict(
            dimension="demand",
            rule="context",
            family="Weather",
            role="context",
            kind="indicator",
            reason="All available regional HDD/CDD/anomaly indicators; no petroleum-demand causality assumed",
        )
    if metric == "flights":
        return dict(
            dimension="demand",
            rule="context",
            family="Aviation",
            role="context",
            kind="indicator",
            reason="All available aviation geographies and frequencies; overlapping scopes are not summed",
        )
    if metric in ("shipping_activity", "port_activity"):
        return dict(
            dimension="physical",
            rule="context",
            family="Shipping",
            role="context",
            kind="indicator",
            reason="Prepared shipping activity by native geography; overlapping groups are not summed and no barrel impacts are inferred",
        )
    if s.get("commodity") != "oil":
        return dict(excluded="Not an oil-market input")
    if frequency in ("annual", "quarterly"):
        dimension = {
            "production": "supply",
            "consumption": "demand",
            "throughput": "physical",
            "stocks": "inventories",
            "capacity": "physical",
            "reserves": "supply",
        }.get(metric)
        return (
            dict(
                dimension=dimension,
                rule="context",
                family="Structural history",
                role="context",
                kind="structural",
                reason="Low-frequency structural context; never a current daily vote",
            )
            if dimension
            else dict(excluded="Low-frequency metadata without a fundamental measure")
        )
    if frequency not in ("daily", "weekly", "monthly"):
        return dict(
            excluded="Unsupported directional cadence; audited but not resampled"
        )
    if source == "EIA" and frequency == "weekly":
        if metric == "production":
            return dict(
                dimension="supply",
                rule="production",
                family="US production",
                role="vote",
                kind="single",
                polarity=-1,
            )
        if metric == "product_supplied":
            return dict(
                dimension="demand",
                rule="flow",
                family="US products",
                role="vote",
                kind="single",
            )
        if metric == "stocks":
            role = (
                "vote"
                if scope == "commercial_excluding_spr"
                or (scope == "national" and product in ("gasoline", "diesel_gasoil"))
                else "context"
            )
            dimension = "physical" if s.get("facility") == "cushing" else "inventories"
            if dimension == "physical":
                role = "vote"
            return dict(
                dimension=dimension,
                rule="stocks" if role == "vote" else "context",
                family="Cushing"
                if dimension == "physical"
                else "US crude"
                if scope == "commercial_excluding_spr"
                else "US products",
                role=role,
                kind="single",
                reason="Strategic, PADD and additional product stocks remain separate context",
            )
        if metric == "throughput":
            return dict(
                dimension="physical",
                rule="flow",
                family="US refinery runs",
                role="vote",
                kind="single",
            )
        if metric in ("imports", "exports", "utilization"):
            return dict(
                dimension="physical",
                rule="context",
                family="US physical flows",
                role="context",
                kind="single",
            )
    if source == "EIA International" and frequency == "monthly":
        if metric == "production":
            world = s.get("region") == "World" and product == "total_liquids"
            return dict(
                dimension="supply",
                rule="production" if world else "context",
                family="International production",
                role="vote" if world else "context",
                kind="single" if not s.get("country") else "cohort",
                polarity=-1,
                reason="World total liquids is the primary aggregate; country/region/component breakdowns never add duplicate world votes",
            )
        if metric == "consumption":
            return dict(
                dimension="demand",
                rule="flow",
                family="International demand",
                role="vote" if s.get("country") else "context",
                kind="cohort" if s.get("country") else "single",
            )
    if source == "JODI":
        if metric in ("production", "consumption", "throughput", "imports", "exports"):
            dimension = {
                "production": "supply",
                "consumption": "demand",
                "throughput": "physical",
                "imports": "physical",
                "exports": "physical",
            }[metric]
            role = (
                "vote"
                if metric in ("production", "consumption", "throughput")
                and (product == "crude" or product == "total_petroleum_products")
                else "context"
            )
            return dict(
                dimension=dimension,
                rule="production"
                if metric == "production"
                else "flow"
                if role == "vote"
                else "context",
                family="JODI " + metric,
                role=role,
                kind="cohort",
                polarity=-1 if metric == "production" else 1,
            )
        if metric in ("stocks", "stock_change"):
            physical = metric == "stocks" and "/CLOSTLV/" in s["source_series_id"]
            return dict(
                dimension="inventories",
                rule="stocks"
                if physical and product in PRIMARY_PRODUCTS
                else "context",
                family="JODI inventories",
                role="vote" if physical and product in PRIMARY_PRODUCTS else "context",
                kind="cohort" if physical else "single",
                reason="Reported closing stocks, ownership unsplit; stock changes and overlapping product detail are separate",
            )
    if source == "Eurostat":
        if scope.startswith(("eurostat_bilateral:", "eurostat_special_partner:")):
            return dict(
                excluded="Partner detail of an individual reporter; its total is already the reporter-level series"
            )
        if metric == "stocks":
            physical = scope.startswith("eurostat:STKCL_NAT:") and s["unit"] != "days"
            return dict(
                dimension="inventories",
                rule="stocks"
                if physical and product in PRIMARY_PRODUCTS
                else "context",
                family="European inventories",
                role="vote" if physical and product in PRIMARY_PRODUCTS else "context",
                kind="cohort" if physical else "detail",
                reason="Territorial physical stocks separate from held-abroad/bilateral/obligation/cover concepts",
            )
        if metric == "consumption":
            comparable = scope.startswith("eurostat:ND_TP:")
            return dict(
                dimension="demand",
                rule="flow"
                if comparable and product in PRIMARY_PRODUCTS
                else "context",
                family="European demand",
                role="vote"
                if comparable and product in PRIMARY_PRODUCTS
                else "context",
                kind="cohort" if comparable else "detail",
            )
        if metric in ("production", "throughput", "imports", "exports", "stock_change"):
            dimension = {
                "production": "supply",
                "throughput": "physical",
                "imports": "physical",
                "exports": "physical",
                "stock_change": "inventories",
            }[metric]
            role = (
                "vote"
                if metric == "production"
                and scope.startswith("eurostat:IPRD:")
                and product == "crude"
                else "context"
            )
            return dict(
                dimension=dimension,
                rule="production" if role == "vote" else "context",
                family="European " + metric,
                role=role,
                kind="cohort",
                polarity=-1 if metric == "production" else 1,
            )
    if source in OFFICIAL:
        if metric == "production":
            national = scope == "national" or scope in (
                "ppac:production",
                "nbs:designated_size",
                "aps:production",
            )
            upstream = product in ("crude", "crude_and_condensate")
            return dict(
                dimension="supply",
                rule="production" if national and upstream else "context",
                family="Official production",
                role="vote" if national and upstream else "context",
                kind="single" if national or source in ("NBS", "PPAC") else "detail",
                polarity=-1,
                reason="Published national upstream production; refinery outputs and incomplete field/region aggregates are not independent national totals",
            )
        if metric == "consumption":
            return dict(
                dimension="demand",
                rule="flow" if product in PRIMARY_PRODUCTS else "context",
                family="Official demand",
                role="vote" if product in PRIMARY_PRODUCTS else "context",
                kind="single",
            )
        if metric == "stocks":
            # Definition classifier supplied by the existing inventory view.
            measure = s.get("measure", "")
            physical = measure not in (
                "stock_adjustment",
                "days_cover",
                "product_equivalent",
                "legal_obligation",
            ) and not any(
                word in scope.lower()
                for word in ("including_bilateral", "net_bilateral", "product_equiv")
            )
            return dict(
                dimension="inventories",
                rule="stocks"
                if physical and product in PRIMARY_PRODUCTS
                else "context",
                family="Official inventories",
                role="vote" if physical and product in PRIMARY_PRODUCTS else "context",
                kind="single",
                reason="Separate native physical-stock definitions; no national/product overlap sums",
            )
        if metric in ("throughput", "imports", "exports"):
            return dict(
                dimension="physical",
                rule="flow" if metric == "throughput" else "context",
                family="Official refining"
                if metric == "throughput"
                else "Official trade",
                role="vote" if metric == "throughput" else "context",
                kind="single",
            )
    if source == "Mysteel" and metric == "stocks":
        return dict(
            dimension="inventories",
            rule="stocks",
            family="China survey inventories",
            role="vote",
            kind="single",
            reason="Commercial refinery survey, not national stocks; combined and component series are not summed",
        )
    if source == "UN Comtrade" and metric in ("imports", "exports", "net_imports"):
        return dict(
            dimension="physical",
            rule="context",
            family="UN Comtrade trade",
            role="context",
            kind="single" if scope == "national" else "detail",
            reason="Published national totals and partner observations are separate; no mirror substitution, partner-total sums, currency-to-volume or density assumptions",
        )
    if source == "GACC" and metric in ("imports", "exports"):
        return dict(
            dimension="physical",
            rule="context",
            family="China customs trade",
            role="context",
            kind="single",
        )
    if source == "EIA" and metric in (
        "production",
        "stocks",
        "shipping_activity",
        "throughput",
        "imports",
        "exports",
    ):
        return dict(
            dimension="supply"
            if metric == "production"
            else "inventories"
            if metric == "stocks"
            else "physical",
            rule="context",
            family="US monthly detail",
            role="context",
            kind="single",
        )
    return dict(
        excluded="No justified directional relationship for this definition; full availability/completeness remains audited"
    )
