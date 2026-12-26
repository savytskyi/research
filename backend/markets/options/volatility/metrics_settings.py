"""Configuration for volatility metrics shared by collection and publication."""

from dataclasses import dataclass, field

from .compass import CompassSettings
from .skew import SkewPolicy


DEFAULT_RANK_WINDOWS = (
    {"id": "1y", "label": "1 year", "days": 365, "min_observations": 200},
    {"id": "all", "label": "All history", "days": None, "min_observations": 60},
)


@dataclass(frozen=True)
class MetricsSettings:
    rv_windows: tuple = (5, 10, 20, 60)
    reference_rv: int = 20
    focus_min_dte_days: float = 7.0
    constant_maturity_days: float = 30.0
    constant_maturity_min_dte_days: float = (
        7.0  # like focus: near-expiry vols are noisy
    )
    constant_maturity_max_flat_days: float = 10.0
    rank_windows: tuple = DEFAULT_RANK_WINDOWS
    vol_of_vol_window: int = 20
    settlement_product: str = "CL"
    ovx: dict | None = field(
        default_factory=lambda: {"dataset": "ovx_daily", "column": "OVXCLS"}
    )
    skew: SkewPolicy = field(default_factory=SkewPolicy)
    compass: CompassSettings = field(default_factory=CompassSettings)

    @classmethod
    def from_config(cls, volatility):
        values = dict((volatility or {}).get("metrics") or {})
        if "skew" in values:
            values["skew"] = SkewPolicy.from_config(values["skew"])
        if "compass" in values:
            values["compass"] = CompassSettings.from_config(values["compass"])
        for key in ("rv_windows", "rank_windows"):
            if key in values:
                values[key] = tuple(values[key])
        return cls(**{k: v for k, v in values.items() if k in cls.__dataclass_fields__})
