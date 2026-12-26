"""Plain IBKR contract identities, independent of the ib_async object model."""

from dataclasses import dataclass, field

from .domain import ProviderReference


@dataclass(frozen=True)
class FutureContract:
    con_id: int
    symbol: str
    local_symbol: str
    exchange: str
    currency: str
    contract_month: str
    last_trade_date: str  # lastTradeDateOrContractMonth as reported by IBKR
    multiplier: float | None
    trading_class: str
    real_expiration_date: str = ""
    last_trade_time: str = ""
    time_zone: str = ""
    details: dict = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True)
class OptionContract:
    """IBKR capture DTO. Exact cross-provider identity lives in domain.OptionContract."""

    con_id: int
    underlying_con_id: int
    symbol: str
    local_symbol: str
    trading_class: str
    exchange: str
    currency: str
    expiry: str  # YYYYMMDD option last trade date
    strike: float
    right: str  # 'C' or 'P'
    multiplier: float | None
    underlying_month: str = ""
    last_trade_time: str = ""
    time_zone: str = ""
    details: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def expiry_key(self):
        return (self.underlying_con_id, self.trading_class, self.expiry)

    @property
    def provider_reference(self) -> ProviderReference | None:
        if self.con_id <= 0:
            return None
        return ProviderReference("ibkr", "con_id", str(self.con_id))


@dataclass
class MarketDataResult:
    """One contract's final ticker state after a batch, plus any IBKR errors for it."""

    con_id: int
    raw: dict | None
    errors: list = field(default_factory=list)
    captured_at: object = None
    last_tick_at: str | None = None


class GatewayError(Exception):
    """Transport/session failure (not a per-contract data gap)."""


class GatewayConnectError(GatewayError):
    """Could not establish a gateway session."""


class PaperAccountError(GatewayError):
    pass
