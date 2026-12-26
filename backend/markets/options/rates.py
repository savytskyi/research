"""Risk-free rate providers and premium discounting for options analytics.

The default chain reads the scheduled H.15 secondary-market three-month bill
rate and records its origin. A configured fallback is flagged in each quote.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import logging
import math
from pathlib import Path

from backend.storage import LockTimeout, datasets, for_root
from backend.storage.path_io import data_mtime, read_data_rows
from backend.storage.paths import locate

log = logging.getLogger("options.rates")


@dataclass(frozen=True)
class RateQuote:
    rate: float  # continuously-compounded annual rate, decimal (0.04 = 4%)
    source: str
    as_of: str | None = None
    fallback: bool = False  # a configured constant, not a market rate


class FixedRate:
    """A configured constant. Used as the documented fallback, never an implicit zero."""

    def __init__(self, rate, source="configured"):
        self.value, self.source = float(rate), source

    def rate(self, on_date, tenor_years):
        return RateQuote(self.value, self.source, fallback=True)


def continuous_rate(percent, basis, maturity_days=None):
    """A quoted rate in percent -> continuously-compounded decimal.

    ``bank_discount``: T-bill discount yield (H.15 DTB3 equivalent), price = 1 - d·days/360.
    ``annual``: annually compounded yield.
    """
    if basis == "bank_discount":
        discount = percent / 100.0 * maturity_days / 360.0
        return -math.log1p(-discount) * 365.0 / maturity_days if discount < 1 else None
    if basis == "annual":
        return math.log1p(percent / 100.0) if percent > -100 else None
    raise ValueError(f"Unknown rate basis: {basis!r}")


class CsvRate:
    """Latest locally stored percent quote available at the valuation cutoff."""

    def __init__(
        self,
        path,
        column,
        max_age_days=10,
        basis="annual",
        maturity_days=None,
        refresh_hours=None,
        *,
        source,
        require_capture=False,
    ):
        if basis == "bank_discount" and (maturity_days is None or maturity_days <= 0):
            raise ValueError("bank_discount rates need maturity_days")
        self.source, self.require_capture = source, require_capture
        self.path, self.column, self.max_age_days = Path(path), column, max_age_days
        self.basis, self.maturity_days, self.refresh_hours = (
            basis,
            maturity_days,
            refresh_hours,
        )

    @property
    def dataset(self):
        return self.path.stem

    def needs_refresh(self, now):
        """Check whether an explicitly refreshable input needs an update."""
        if self.refresh_hours is None:
            return False
        mtime = data_mtime(self.path)
        if mtime is None:
            return True
        written = datetime.fromtimestamp(mtime, timezone.utc)
        return now - written > timedelta(hours=self.refresh_hours)

    def rate(self, on_date, tenor_years, *, cutoff=None):
        return self._rate(read_data_rows(self.path), on_date, cutoff)

    def snapshot(self):
        # Release the rate database connection before opening an options reader.
        found = locate(self.path)
        if found is None:
            rows = read_data_rows(self.path)
        else:
            storage, ref = found
            storage = for_root(
                storage.settings.root,
                overrides={"lock_timeout": 4, "read_idle_seconds": 0},
            )
            try:
                rows = (
                    datasets.read(
                        storage,
                        ref.dataset,
                        ref.edition,
                        dtype=str,
                        keep_default_na=False,
                    ).to_dict("records")
                    if storage.database_for(ref.dataset).path.exists()
                    else []
                )
            except LockTimeout:
                log.warning(
                    "Rate dataset %s is busy; using the configured fallback",
                    ref.dataset,
                )
                rows = []
        return RateSnapshot(self, rows)

    def _rate(self, rows, on_date, cutoff):
        latest = None
        for row in rows:
            try:
                observed = date.fromisoformat(row["observation_date"])
                value = float(row[self.column])
            except (KeyError, TypeError, ValueError):
                continue
            if self.require_capture:
                try:
                    first_seen = datetime.fromisoformat(row["first_seen_at"])
                except (KeyError, TypeError, ValueError):
                    continue
                if first_seen.tzinfo is None or (
                    first_seen > cutoff
                    if cutoff is not None
                    else first_seen.date() > on_date
                ):
                    continue
            if (
                observed <= on_date
                and math.isfinite(value)
                and (latest is None or observed >= latest[0])
            ):
                latest = (observed, value)
        if latest is None or on_date - latest[0] > timedelta(days=self.max_age_days):
            return None
        rate = continuous_rate(latest[1], self.basis, self.maturity_days)
        return (
            None
            if rate is None
            else RateQuote(rate, f"{self.source}:{self.dataset}", latest[0].isoformat())
        )


@dataclass(frozen=True)
class RateSnapshot:
    provider: CsvRate
    rows: list

    def rate_at(self, cutoff, tenor_years, *, on_date):
        return self.provider._rate(self.rows, on_date, cutoff)


class ChainedRate:
    def __init__(self, providers):
        self.providers = list(providers)

    def snapshot(self):
        return ChainedRate(
            provider.snapshot() if isinstance(provider, CsvRate) else provider
            for provider in self.providers
        )

    def rate(self, on_date, tenor_years):
        return self.rate_at(None, tenor_years, on_date=on_date)

    def rate_at(self, cutoff, tenor_years, *, on_date):
        for provider in self.providers:
            quote = (
                provider.rate(on_date, tenor_years, cutoff=cutoff)
                if isinstance(provider, CsvRate)
                else rate_at(provider, cutoff, tenor_years, on_date=on_date)
            )
            if quote is not None:
                return quote
            log.info(
                "Rate provider %s unavailable; trying next", type(provider).__name__
            )
        raise ValueError(
            "No risk-free rate available; configure volatility.rates.providers"
        )


def rate_at(provider, cutoff, tenor_years, *, on_date=None):
    """Use the precise instant for providers that track quote availability."""
    day = on_date or cutoff.date()
    if hasattr(provider, "rate_at"):
        return provider.rate_at(cutoff, tenor_years, on_date=day)
    return provider.rate(day, tenor_years)


def rate_provider(settings, root):
    providers = []
    for item in settings.get("providers", []):
        if item["type"] in ("fred_csv", "publisher_csv"):
            if item["type"] == "fred_csv" and (item["dataset"], item["column"]) != (
                "treasury_bill_3m_daily",
                "DTB3",
            ):
                continue  # Upgraded configurations: only DTB3 has a publisher binding (H.15).
            providers.append(
                CsvRate(
                    Path(root) / "data/clean/us_macro" / f"{item['dataset']}.csv",
                    item["column"],
                    item.get("max_age_days", 10),
                    item.get("basis", "annual"),
                    item.get("maturity_days"),
                    source="fed:h15",
                    require_capture=True,
                )
            )
        elif item["type"] == "fixed":
            providers.append(FixedRate(item["rate"], item.get("source", "configured")))
        else:
            raise ValueError(f"Unknown rate provider type: {item['type']!r}")
    return ChainedRate(providers)


def refresh_sources(provider, refresh, now=None):
    """Bring explicitly refreshable inputs up to date with ``refresh(dataset)``.

    Failures are logged, not raised: the chain then uses the last stored value while it is
    within ``max_age_days``, else the flagged fallback. Returns the datasets refreshed.
    """
    now = now or datetime.now(timezone.utc)
    refreshed = []
    for source in getattr(provider, "providers", [provider]):
        if isinstance(source, CsvRate) and source.needs_refresh(now):
            try:
                refresh(source.dataset)
                refreshed.append(source.dataset)
            except Exception as exc:
                log.warning("Refreshing rate data %s failed: %s", source.dataset, exc)
    return refreshed


# Premium discounting -------------------------------------------------------------
# CME NYMEX LO options pay the premium up front, so the strip is carried forward with
# exp(rT). Futures-style margined options (e.g. ICE Brent) carry no financing, so the
# factor is 1. Kept here so the calculation engine never hardcodes either convention.
DISCOUNTING = {
    "premium_paid_upfront": lambda rate, years: math.exp(rate * years),
    "futures_style_margin": lambda rate, years: 1.0,
}


def growth_factor(discounting, rate, years):
    try:
        return DISCOUNTING[discounting](rate, years)
    except KeyError:
        raise ValueError(f"Unknown discounting convention: {discounting!r}") from None
