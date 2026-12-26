"""IBKR What-If previews over a dedicated guarded, read-only API session."""

from datetime import UTC, datetime

from backend.common.testguard import under_test

from .domain import MarginEstimate
from .ibkr import GatewayError, IbkrGateway
from .domain import broker_number
from .margin import currency_code, exact_mapping
from .providers import CollectionUnavailable
from .readonly import ReadOnlyViolation

READ_ONLY_API = 321


class IbkrPreviewGateway(IbkrGateway):
    def _new_session(self, ib_async):
        if under_test():
            raise RuntimeError("Use a synthetic IBKR preview gateway in tests")
        return super()._new_session(ib_async, allow_option_previews=True)

    def preview_option(self, contract, *, account, quantity, price, deadline):
        from ib_async import LimitOrder, RequestError

        if account is None and len(self.accounts) == 1:
            account = self.accounts[0]
        if account not in self.accounts:
            raise CollectionUnavailable("Select an exact managed IBKR margin account")
        order = LimitOrder(
            "BUY" if quantity > 0 else "SELL",
            int(abs(quantity)),
            float(price),
            account=account,
            tif="DAY",
            openClose="O",
            whatIf=True,
            transmit=True,
        )
        try:
            self.ib.RaiseRequestErrors = True
            self.settings["request_timeout_seconds"] = min(6, deadline.remaining())
            summary = self._request(
                "account margin currency", lambda: self.ib.accountSummaryAsync(account)
            )
            currencies = {
                row.currency
                for row in summary
                if row.account == account
                and row.tag in ("InitMarginReq", "MaintMarginReq")
                and currency_code(row.currency)
            }
            if len(currencies) != 1:
                raise CollectionUnavailable(
                    "IBKR account margin currency could not be verified"
                )
            self.settings["request_timeout_seconds"] = min(6, deadline.remaining())
            state = self._request(
                "What-If preview",
                lambda: type(self.ib).whatIfOrderAsync(self.ib, contract, order),
            )
        except RequestError as error:
            raise CollectionUnavailable(
                f"IBKR rejected the preview request (code {error.code})"
            ) from None
        except (GatewayError, ReadOnlyViolation, ValueError):
            if any(
                error.get("code") == READ_ONLY_API
                for error in self.errors.get(contract.conId, ())
            ):
                raise CollectionUnavailable(
                    "TWS rejected the What-If preview because its API is in Read-Only mode (error 321)"
                ) from None
            raise CollectionUnavailable(
                "IBKR What-If preview was unavailable or blocked by the read-only wire guard"
            ) from None
        return state, next(iter(currencies))


class IbkrMarginEstimator:
    def __init__(
        self, chain_provider, *, account=None, preview_gateway=IbkrPreviewGateway
    ):
        self.chain_provider = chain_provider
        self.account = account
        self.preview_gateway = preview_gateway

    def supports_margin(self, order):
        return (
            len(order.candidate.legs) == 1
            and order.candidate.legs[0].contract.underlying.kind
            in ("stock", "etf", "index", "future")
            and order.candidate.legs[0].contract.price_magnifier == 1
            and order.candidate.legs[0].quantity % 1 == 0
        )

    def estimate_margin(self, order, *, deadline):
        if not self.supports_margin(order):
            raise CollectionUnavailable(
                "IBKR preview requires one whole-quantity listed option with an unmagnified quote"
            )
        leg = order.candidate.legs[0]
        mapping = exact_mapping(self.chain_provider, "ibkr", leg.contract, deadline)
        contract = self.chain_provider.registered.get(mapping.reference)
        if (
            contract is None
            or mapping.reference.namespace != "con_id"
            or str(contract.conId) != mapping.reference.value
        ):
            raise CollectionUnavailable("IBKR listing has no verified option conId")
        price = order.limit_prices[0]
        if broker_number(float(price)) != price:
            raise CollectionUnavailable("IBKR cannot represent the shared limit price")
        with self.chain_provider._gateway(
            deadline, preview_factory=self.preview_gateway
        ) as gateway:
            state, currency = gateway.preview_option(
                contract,
                account=self.account,
                quantity=leg.quantity,
                price=price,
                deadline=deadline,
            )
        initial = broker_number(getattr(state, "initMarginChange", None))
        maintenance = broker_number(getattr(state, "maintMarginChange", None))
        if initial is None and maintenance is None or not currency_code(currency):
            raise CollectionUnavailable(
                "IBKR returned no usable What-If margin amounts and currency"
            )
        return MarginEstimate(
            "ibkr",
            order.candidate,
            datetime.now(UTC),
            currency,
            initial,
            maintenance,
            account_currency=currency,
            incremental_initial=initial,
            incremental_maintenance=maintenance,
            method="ibkr_what_if",
            mappings=(mapping,),
        )
