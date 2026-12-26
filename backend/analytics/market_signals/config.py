"""Eligibility rules and comparison profiles from config/market_signals.json.

A series is evaluated only when a rule matches it. The rule fixes its profile
(comparison method and direction rule) and an explicit editorial relevance.
"""

from dataclasses import dataclass, field
import json
from pathlib import Path

from backend.markets.energy.models import digest

# Bump when a formula or classification changes: stored records carry it and a
# change forces a full recomputation.
ENGINE_VERSION = "2026-12-20.1"
CONFIG_PATH = "config/market_signals.json"

MATCH_FIELDS = (
    "source",
    "metric",
    "product",
    "frequency",
    "unit",
    "scope",
    "country",
    "region",
    "source_series_id",
)


@dataclass(frozen=True)
class Profile:
    name: str
    direction: str
    seasonal_change: bool
    pct_meaningful: bool
    rarity_weight: float
    impact: str
    market: str = "crude_oil"
    contribution: bool = False
    percentile_years: float | None = None
    # Same-period-of-year level comparison; meaningless for positions, spreads and prices.
    seasonal_level: bool = True


@dataclass(frozen=True)
class Assignment:
    profile: Profile
    relevance: float
    base_relevance: float
    country_weight: float
    rule_index: int
    market: str


@dataclass
class Config:
    raw: dict
    profiles: dict = field(default_factory=dict)

    @property
    def digest(self):
        return digest([ENGINE_VERSION, self.raw])

    @property
    def scoring(self):
        return self.raw["scoring"]

    def window(self, frequency, irregular=False):
        if frequency == "weekly" and irregular:
            return self.raw["windows"]["weekly_irregular"]
        return self.raw["windows"][frequency]

    def country_weight(self, country):
        weights = self.raw["country_weights"]
        for name, tier in weights.items():
            if isinstance(tier, dict) and country in tier["countries"]:
                return tier["weight"]
        return weights["default"]

    def scope_class(self, scope):
        return self.raw["comparable_scopes"].get(scope, scope)

    def assign(self, meta):
        """First matching rule -> Assignment, or None when the series is not eligible."""
        for index, rule in enumerate(self.raw["rules"]):
            if not matches(rule, meta):
                continue
            name = rule.get("profile") or rule.get("profile_by_metric", {}).get(
                meta["metric"]
            )
            if not name:
                return None
            profile = self.profiles[name]
            weight = (
                self.country_weight(meta.get("country"))
                if rule.get("scale_by_country")
                else 1.0
            )
            market = rule.get("market") or (
                "natural_gas"
                if meta.get("commodity") in ("gas", "lng")
                else profile.market
            )
            return Assignment(
                profile,
                round(rule["relevance"] * weight, 4),
                rule["relevance"],
                weight,
                index,
                market,
            )
        return None


def matches(rule, meta):
    for key in MATCH_FIELDS:
        if key in rule:
            allowed = rule[key] if isinstance(rule[key], list) else [rule[key]]
            if meta.get(key) not in allowed:
                return False
    if "scope_prefix" in rule and not any(
        (meta.get("scope") or "").startswith(p) for p in rule["scope_prefix"]
    ):
        return False
    if "source_series_id_suffix" in rule and not any(
        meta["source_series_id"].endswith(s) for s in rule["source_series_id_suffix"]
    ):
        return False
    if rule.get("country_required") and not meta.get("country"):
        return False
    return True


def load(root, raw=None):
    raw = raw if raw is not None else json.loads((Path(root) / CONFIG_PATH).read_text())
    profiles = {}
    for name, item in raw["profiles"].items():
        profiles[name] = Profile(
            name=name,
            direction=item["direction"],
            seasonal_change=item["seasonal_change"],
            pct_meaningful=item["pct_meaningful"],
            rarity_weight=item["rarity_weight"],
            impact=item["impact"],
            market=item.get("market", "crude_oil"),
            contribution=item.get("contribution", False),
            percentile_years=item.get("percentile_years"),
            seasonal_level=item.get("seasonal_level", True),
        )
    for index, rule in enumerate(raw["rules"]):
        names = (
            [rule["profile"]]
            if "profile" in rule
            else list(rule.get("profile_by_metric", {}).values())
        )
        if not names or any(n not in profiles for n in names):
            raise ValueError(f"market_signals rule {index} names an unknown profile")
        if not 0 <= rule["relevance"] <= 1:
            raise ValueError(
                f"market_signals rule {index}: relevance must be within 0..1"
            )
    return Config(raw=raw, profiles=profiles)
