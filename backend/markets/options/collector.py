"""Futures-options chain snapshot: discover -> qualify -> batched market data -> persist."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import logging

from .config import underlying_settings
from .discovery import (
    eligible,
    expiry_text,
    group_contracts,
    limit_expiries,
    option_months,
    sample_strikes,
    select_futures,
    within_strike_range,
)
from .expiration import broker_last_trade, next_cash_session
from .models import GatewayError, MarketDataResult, PaperAccountError
from .values import (
    NEW_YORK,
    completeness,
    future_fields,
    iso,
    option_fields,
    reference_price,
    residual_raw,
    trading_date,
)

log = logging.getLogger("options.collector")
# Contract-level codes worth retrying in a later, smaller batch (max tickers / pacing / timeouts).
RETRYABLE_CODES = {100, 101, 162, 366, 420}
PERMISSION_CODES = {354, 10089, 10090, 10091, 10168, 10186, 10197}


def clock_text(seconds):
    seconds = max(0, int(round(seconds)))
    hours, rest = divmod(seconds, 3600)
    return (
        f"{hours}:{rest // 60:02d}:{rest % 60:02d}"
        if hours
        else f"{rest // 60:02d}:{rest % 60:02d}"
    )


def strike_text(value):
    return f"{value:g}"


def describe_batch(batch, names):
    """'CLZ6 LO 20261117 K 45-85 (80)' segments for the (future, class, expiry) groups in a batch."""
    segments = {}
    for c in batch:
        segments.setdefault(c.expiry_key, []).append(c.strike)
    return "; ".join(
        f"{names.get(k[0], k[0])} {k[1]} {k[2]} K {strike_text(min(v))}-{strike_text(max(v))} ({len(v)})"
        for k, v in segments.items()
    )


def chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def observation_row(
    run_id,
    contract,
    contract_row_id,
    result,
    td,
    underlying,
    attempt,
    raw_storage="residual",
):
    """Never raises for bad market data: any problem becomes a 'failed' row with the reason.

    ``raw_storage`` 'residual' keeps only the raw ticker keys not parsed into columns (see
    values.residual_raw); 'full' keeps the whole ticker. A row that fails to parse keeps it whole."""
    errors = list(result.errors) if result else []
    row = dict(
        run_id=run_id,
        option_contract_id=contract_row_id,
        underlying_con_id=contract.underlying_con_id,
        captured_at=iso(result.captured_at)
        if result and result.captured_at
        else iso(datetime.now(timezone.utc)),
        trading_date=td,
        attempts=attempt,
        last_tick_at=result.last_tick_at if result else None,
        raw={},
    )
    if underlying:
        row.update(
            underlying_quote_id=underlying["id"],
            underlying_price=underlying["price"],
            underlying_price_source=underlying["source"],
        )
    try:
        raw = result.raw if result else None
        if raw:
            fields = option_fields(raw, contract.right)
            row.update(fields)
            row["raw"] = raw if raw_storage == "full" else residual_raw(raw)
            # Classify on market fields only: run/underlying columns are always set.
            row["status"], row["missing"] = completeness(fields)
        else:
            row["status"], row["missing"] = "failed", ["no_market_data"]
    except Exception as exc:  # malformed ticker; keep the contract's failure visible
        errors.append({"code": None, "message": f"parse error: {exc!r}"})
        row["raw"] = raw
        row["status"], row["missing"] = "failed", ["parse_error"]
    if errors:
        row["error_codes"] = sorted(
            {e.get("code") for e in errors if e.get("code") is not None}
        )
        row["error_message"] = "; ".join(
            dict.fromkeys(str(e.get("message", "")) for e in errors)
        )[:1000]
    return row


def missing_open_interest(row):
    """A row with market data but no open interest. IBKR sends OI (generic tick 101) on its own, sometimes after
    the batch stopped waiting: such contracts had OI in the snapshot before and after (2026-10-29: 281 of 283).
    One retry in the existing retry pass recovers it; a NULL OI is never stored as zero."""
    return row.get("status") == "partial" and "open_interest" in (
        row.get("missing") or []
    )


def missing_quote_near_money(row, strike, band):
    """A row with market data but no two-sided quote, struck within ``band`` (fraction) of its future.
    Near-money quotes drive ATM / model-free IV; IBKR often delivers them after greeks and OI, so a batch
    that stops waiting early leaves exactly these rows quote-less."""
    price = row.get("underlying_price")
    return (
        band is not None
        and row.get("status") == "partial"
        and "bid_ask" in (row.get("missing") or [])
        and bool(price)
        and abs(strike / price - 1.0) <= band
    )


def validate_run(
    stats, requested, fatal, discovery_errors, policy, uncollected=None, near_money=None
):
    """Final run status. Only 'ok' / 'partial' runs are usable snapshots (analytics never read the others).

    failed   no contract returned data; or the session was lost and ``uncollected`` contracts were never
             requested (an interrupted chain is not a snapshot); or fewer than ``min_data_share`` of the requested
             contracts returned any market value (a mostly-empty chain would read as large OI/GEX drops)
    partial  usable, but some contracts returned nothing, an option month could not be discovered, or the
             session was lost only during the retry pass (every contract had been requested once)
    ok       every requested contract returned data
    A usable run is also downgraded to 'partial' when fewer than ``min_near_money_quote_share`` of the
    near-money rows (``near_money``: (with two-sided quote, total)) have a bid and ask: the chain's OI and
    greeks are fine, but implied volatility from it is not.
    Returns (status, error, validation details). The rows of a failed run stay stored for debugging.
    """
    with_data = stats["complete_count"] + stats["partial_count"]
    share = with_data / requested if requested else None
    minimum = float(policy.get("min_data_share", 0.5))
    reason = None
    if requested and not with_data:
        reason = "no market data received for any contract"
    elif fatal and (uncollected is None or uncollected > 0):
        reason = (
            f"interrupted: {fatal} ({uncollected if uncollected is not None else requested - with_data} of "
            f"{requested} contracts never collected)"
        )
    elif share is not None and share < minimum:
        reason = f"only {share:.1%} of {requested} requested contracts returned market data (minimum {minimum:.0%})"
    quoted, near_total = near_money or (0, 0)
    quote_share = quoted / near_total if near_total else None
    quote_minimum = float(policy.get("min_near_money_quote_share", 0))
    warning = None
    if quote_share is not None and quote_share < quote_minimum:
        warning = (
            f"only {quoted} of {near_total} near-money contracts ({quote_share:.0%}) have a bid and ask "
            f"(minimum {quote_minimum:.0%})"
        )
    if reason:
        status = "failed"
    else:
        status = (
            "partial"
            if stats["failed_count"] or discovery_errors or fatal or warning
            else "ok"
        )
    validation = dict(
        passed=reason is None,
        reason=reason,
        warning=warning,
        requested=requested,
        with_data=with_data,
        uncollected=uncollected,
        session_lost=fatal,
        data_share=None if share is None else round(share, 4),
        min_data_share=minimum,
        near_money_quotes=quoted,
        near_money_contracts=near_total,
        near_money_quote_share=None if quote_share is None else round(quote_share, 4),
        min_near_money_quote_share=quote_minimum,
        discovery_errors=discovery_errors,
    )
    return status, reason, validation


class SnapshotCollector:
    def __init__(self, gateway, store, config, *, clock=None):
        self.gateway, self.store, self.config = gateway, store, config
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.run_id = None

    def event(self, stage, level, message, **kw):
        log.log(
            logging.WARNING if level in ("warning", "error") else logging.INFO,
            "%s: %s",
            stage,
            message,
        )
        if self.run_id is not None:
            self.store.event(self.run_id, stage, level, message, **kw)

    def run(
        self,
        symbol,
        *,
        months=None,
        dry_run=False,
        future_con_id=None,
        expiry=None,
        trading_class=None,
        limit=None,
        spec_overrides=None,
    ):
        """``spec_overrides`` narrows the configured chain policy for one job (e.g. volatility: LO only)."""
        spec = underlying_settings(symbol, self.config["underlyings"][symbol])
        spec.update(spec_overrides or {})
        if months is not None:
            spec["months"] = months
        coll = self.config["collection"]
        if "snapshot_windows" in spec:
            coll = {**coll, "retry_failed_passes": 0, "stall_reconnects": 0}
        started = self.clock()
        summary = dict(
            symbol=symbol, started_at=iso(started), dry_run=dry_run, status="running"
        )
        try:
            ibkr = self.config["ibkr"]
            log.info(
                "Connecting to IBKR %s:%s (client id %s, read-only) ...",
                ibkr.get("host"),
                ibkr.get("port"),
                ibkr.get("client_id"),
            )
            self.gateway.connect()
            td = trading_date(started, spec.get("session_rollover_hour_et"))
            log.info(
                "Connected (%s account); %s %s snapshot for trading date %s%s",
                self.gateway.account_mode,
                symbol,
                spec["exchange"],
                td,
                " [dry run]" if dry_run else "",
            )
            summary.update(trading_date=td, account_mode=self.gateway.account_mode)
            if not dry_run:
                aborted = self.store.abort_stale_runs(
                    symbol, coll.get("stale_run_hours", 1)
                )
                if aborted:
                    log.warning(
                        "Marked %s unfinished earlier run(s) as aborted", aborted
                    )
                revalidated = self.store.revalidate_runs(
                    float(coll.get("validation", {}).get("min_data_share", 0.5)), symbol
                )
                if revalidated:
                    log.warning(
                        "Marked earlier run(s) %s as failed (below the minimum data share)",
                        revalidated,
                    )
                self.run_id = self.store.start_run(
                    symbol,
                    spec["exchange"],
                    iso(started),
                    td,
                    dict(spec=spec, collection=coll),
                    self.gateway.account_mode,
                    self.config["ibkr"].get("market_data_type"),
                )
                summary["run_id"] = self.run_id
            self._collect(
                spec,
                coll,
                started,
                td,
                summary,
                dry_run,
                future_con_id,
                expiry,
                trading_class,
                limit,
            )
        except (
            BaseException
        ) as exc:  # incl. KeyboardInterrupt: never leave a run 'running'
            status = "failed" if isinstance(exc, Exception) else "aborted"
            summary.update(status=status, error=f"{type(exc).__name__}: {exc}")
            if self.run_id is not None:
                self.store.update_run(
                    self.run_id,
                    status=status,
                    finished_at=iso(self.clock()),
                    error=summary["error"],
                    **self.store.run_statistics(self.run_id),
                )
            if not isinstance(exc, (GatewayError, PaperAccountError)):
                raise
        finally:
            try:
                self.gateway.stop_underlyings()
            finally:
                self.gateway.close()
        summary["finished_at"] = iso(self.clock())
        summary["duration_seconds"] = (self.clock() - started).total_seconds()
        return summary

    def _collect(
        self,
        spec,
        coll,
        started,
        td,
        summary,
        dry_run,
        future_con_id,
        expiry,
        trading_class,
        limit,
    ):
        today = started.astimezone(NEW_YORK).date()
        seen_at = iso(started)

        # 1. Futures: actual IBKR contracts sorted by expiry, never synthetic continuous symbols.
        all_futures = self.gateway.futures(spec)
        commodity = "snapshot_windows" in spec
        selected = select_futures(
            all_futures,
            None if commodity else spec.get("months"),
            today,
            spec.get("future_trading_class"),
        )
        if future_con_id:
            selected = [
                f
                for f in select_futures(all_futures, None, today)
                if f.con_id == future_con_id
            ]
        if not selected:
            raise GatewayError(
                f"No unexpired {spec['symbol']} futures discovered on {spec['exchange']}"
            )

        # Listed FOPs match the option contract month, and report the actual futures conId.
        # Serial metal futures often have no options; discover the chain before selecting its underlyings.
        discovered, self.discovery_errors = {}, 0
        horizon = spec.get("max_days_to_expiry")
        last_month = (
            today + timedelta(days=(horizon if horizon is not None else 120) + 31)
            if commodity
            else None
        )
        lookups = [
            (month, {})
            for month in option_months(selected, today, last_month=last_month)
        ]
        # Exact dates list every trading class, so 0DTE and next-session expiries need no class schedule.
        short_dates = (
            [day.strftime("%Y%m%d") for day in (today, next_cash_session(today))]
            if commodity and spec.get("short_dated")
            else []
        )
        lookups += [(day, dict(trading_classes=())) for day in short_dates]
        for number, (month, scope) in enumerate(lookups, 1):
            log.info(
                "Discovering options [%s/%s] key %s ...",
                number,
                len(lookups),
                month,
            )
            try:
                listed = self.gateway.option_contracts(spec, month, **scope)
                new = sum(1 for c in listed if c.con_id not in discovered)
                for c in listed:
                    discovered.setdefault(c.con_id, c)
                log.info(
                    "  %s listed, %s new (total %s)", len(listed), new, len(discovered)
                )
            except GatewayError as exc:
                self.discovery_errors += 1
                self.event("discover", "error", str(exc), context=dict(month=month))
        summary["contracts_discovered"] = len(discovered)

        # 3. Qualify: map to the selected futures by underConId; apply the configured expiry policy.
        groups, rejected = group_contracts(discovered.values(), selected)
        for reason, count in Counter(reason for _, reason in rejected).items():
            self.event("qualify", "info", f"{count} contracts excluded: {reason}")
        groups = {
            k: v
            for k, v in groups.items()
            if (not expiry or k[2] == expiry)
            and (not trading_class or k[1] == trading_class)
        }
        short_dated = {
            k: v
            for k, v in groups.items()
            if k[2] in short_dates
            and (cutoff := broker_last_trade(v[0])) is not None
            and started < cutoff
        }
        groups = {
            k: [c for c in v if eligible(c, spec, today, started)]
            for k, v in groups.items()
        }
        if commodity:
            listed_futures = selected
            option_futures = {k[0] for k, contracts in groups.items() if contracts}
            monthly = {
                k[0]
                for k, contracts in groups.items()
                if contracts and k[1] == spec.get("monthly_option_class")
            }
            selected = sorted(
                (f for f in selected if f.con_id in option_futures),
                key=lambda f: f.con_id not in monthly,
            )[: spec.get("months")]
            selected_ids = {f.con_id for f in selected}
            groups = {k: v for k, v in groups.items() if k[0] in selected_ids}
            short_ids = {k[0] for k in short_dated} - selected_ids
            selected += [f for f in listed_futures if f.con_id in short_ids]
            if not selected:
                raise GatewayError(
                    f"No eligible {spec['symbol']} futures options returned by IBKR"
                )
        summary["futures"] = [f.local_symbol for f in selected]
        log.info(
            "Futures: %s listed, %s selected: %s",
            len(all_futures),
            len(selected),
            ", ".join(
                f"{f.local_symbol} (conId {f.con_id}, expires {expiry_text(f.last_trade_date, f.real_expiration_date)})"
                for f in selected
            ),
        )
        if not dry_run:
            self.store.upsert_futures(selected, iso(self.clock()))
            self.store.update_run(
                self.run_id,
                futures_count=len(selected),
                selected_futures=[
                    dict(
                        con_id=f.con_id,
                        local_symbol=f.local_symbol,
                        contract_month=f.contract_month,
                        last_trade_date=f.last_trade_date,
                    )
                    for f in selected
                ],
            )
        groups = limit_expiries(
            {k: v for k, v in groups.items() if v},
            spec.get("max_expiries_per_future"),
            spec.get("monthly_option_class"),
        )
        # Added after the expiry cap, so short-dated coverage never displaces a longer expiry.
        groups = {**short_dated, **groups}
        declared = {(k[1], k[2]): len({c.strike for c in v}) for k, v in groups.items()}
        summary["strike_universe"] = sum(2 * n for n in declared.values())

        # Underlying futures stay subscribed for the run; they also anchor the optional strike filter.
        lines = (
            coll["max_market_data_lines"]
            - coll.get("reserved_lines", 0)
            - len(selected)
        )
        if commodity and lines <= 0:
            raise GatewayError(
                "Configured futures subscriptions leave no market-data lines for options"
            )
        if not dry_run:
            self.gateway.start_underlyings(
                [f.con_id for f in selected],
                coll["future_generic_ticks"],
                coll["batch_min_wait_seconds"],
            )
        strike_cap = spec.get("max_strikes_per_expiry")
        strike_range = spec.get("strike_range_pct")
        if not dry_run and (strike_range is not None or strike_cap):
            quotes = self.gateway.underlying_quotes()
            refs = {
                k: reference_price(future_fields(v.raw or {}))[0]
                for k, v in quotes.items()
            }
            if strike_cap:
                unpriced = [f for f in selected if not refs.get(f.con_id)]
                summary["unpriced_futures"] = [f.local_symbol for f in unpriced]
                for future in unpriced:
                    quote = quotes.get(future.con_id)
                    errors = quote.errors if quote else []
                    for error in errors or [dict(message="No usable underlying price")]:
                        self.event(
                            "underlying",
                            "error",
                            f"{future.local_symbol}: {error['message']}",
                            code=error.get("code"),
                            con_id=future.con_id,
                        )
            groups = {
                k: sample_strikes(
                    within_strike_range(v, refs.get(k[0]), strike_range),
                    refs.get(k[0]),
                    strike_cap,
                    strike_range,
                )
                for k, v in groups.items()
            }
        groups = {k: v for k, v in groups.items() if v}
        qualified = [c for contracts in groups.values() for c in contracts]
        summary["expiries"] = len(groups)
        summary["expiry_detail"] = [
            dict(
                future=next(f.local_symbol for f in selected if f.con_id == k[0]),
                trading_class=k[1],
                expiry=k[2],
                contracts=len(v),
            )
            for k, v in groups.items()
        ]
        summary["contracts_qualified"] = len(qualified)
        names = {f.con_id: f.local_symbol for f in selected}
        log.info(
            "Qualified %s contracts in %s option expiries:", len(qualified), len(groups)
        )
        for (future_id, cls, exp), contracts in groups.items():
            strikes = [c.strike for c in contracts]
            log.info(
                "  %-6s %-4s %s  %4s contracts  strikes %s-%s",
                names[future_id],
                cls,
                exp,
                len(contracts),
                strike_text(min(strikes)),
                strike_text(max(strikes)),
            )
        if strike_cap and not qualified and not dry_run:
            raise GatewayError(
                "No option contracts in the configured expiry and strike coverage with a usable futures price"
            )
        requested = qualified[:limit] if limit else qualified
        summary["contracts_requested"] = len(requested)
        batch_size = max(1, min(coll["batch_size"], lines))
        summary["batch_size"] = batch_size
        if dry_run:
            summary["estimated_seconds"] = (
                -(-len(requested) // batch_size) * coll["batch_timeout_seconds"]
            )
            summary["status"] = "dry_run"
            return

        ids, conflicts = self.store.upsert_option_contracts(groups, declared, seen_at)
        for contract, reason in conflicts:
            self.event("qualify", "error", reason, con_id=contract.con_id)
        requested = [c for c in requested if c.con_id in ids]
        self.store.update_run(
            self.run_id,
            expiries_count=len(groups),
            strike_universe_count=summary["strike_universe"],
            contracts_discovered=len(discovered),
            contracts_qualified=len(qualified),
            contracts_requested=len(requested),
        )

        # 4. Batched market data; failures are retried in smaller batches a bounded number of times.
        self.progress = dict(
            names=names,
            started=self.clock(),
            done=0,
            total=len(requested),
            counts=Counter(),
            batches=-(-len(requested) // batch_size),
        )
        log.info(
            "Collecting market data: %s contracts in %s batches of %s (run id %s)",
            len(requested),
            self.progress["batches"],
            batch_size,
            self.run_id,
        )
        wait = dict(
            min_wait=coll["batch_min_wait_seconds"],
            quiet=coll["batch_quiet_seconds"],
            timeout=coll["batch_timeout_seconds"],
        )
        pending, fatal = requested, None
        attempted = set()  # contracts whose market-data request completed in some pass
        reconnect_budget = int(
            coll.get("stall_reconnects", 2)
        )  # consecutive reconnects that brought no data
        self.stall_reconnects = reconnect_budget
        for attempt in range(1, 2 + int(coll.get("retry_failed_passes", 0))):
            retry = []
            self.progress.update(
                attempt=attempt,
                batches=-(-len(pending) // batch_size),
                done=0,
                total=len(pending),
                counts=Counter(),
                started=self.clock(),
            )
            for number, batch in enumerate(chunks(pending, batch_size), 1):
                self.progress["number"] = number
                if fatal:
                    self._save_failed(
                        batch, ids, td, attempt, f"not collected: {fatal}"
                    )
                    continue
                failed = self._batch(batch, ids, td, attempt, wait)
                if (
                    failed is not None
                    and self.stalled
                    and self.stall_reconnects > 0
                    and hasattr(self.gateway, "reconnect")
                ):
                    # A session that silently stops delivering data (2026-10-12: ~880 of 9046 contracts, then
                    # nothing) fails every later batch; a fresh session recovers it.
                    self.stall_reconnects -= 1
                    self.event(
                        "market_data",
                        "warning",
                        "market data stopped without an IBKR error; reconnecting "
                        f"and repeating the batch ({self.stall_reconnects} more if it stays empty)",
                    )
                    try:
                        self.gateway.reconnect()
                        failed = self._batch(batch, ids, td, attempt, wait)
                    except GatewayError as exc:
                        fatal = str(exc)
                        self._save_failed(
                            batch, ids, td, attempt, f"not collected: {fatal}"
                        )
                        continue
                if failed is not None and not self.stalled:
                    self.stall_reconnects = reconnect_budget  # data flows again: a later stall gets its own budget
                if failed is None:  # session-level failure
                    try:
                        self.gateway.ensure_connected()
                        retry.extend(batch)
                    except GatewayError as exc:
                        fatal = str(exc)
                        self._save_failed(
                            batch, ids, td, attempt, f"not collected: {fatal}"
                        )
                    continue
                attempted.update(c.con_id for c in batch)
                retry.extend(failed)
            if not retry or fatal or attempt > int(coll.get("retry_failed_passes", 0)):
                break
            stats = self.store.run_statistics(self.run_id)
            if not (stats["complete_count"] or stats["partial_count"]):
                self.event(
                    "market_data",
                    "error",
                    "no market data received for any contract; not retrying "
                    "(check market-data subscriptions / competing sessions in run events)",
                )
                break
            pending = retry
            batch_size = max(1, batch_size // 2)
            wait = dict(
                wait,
                timeout=coll.get("retry_timeout_seconds", wait["timeout"]),
                quiet=coll.get("retry_quiet_seconds", wait["quiet"]),
            )
            self.event(
                "market_data",
                "info",
                f"retrying {len(retry)} contracts (failed, near money without a "
                f"bid/ask, or without open interest) in pass {attempt + 1} (batch size {batch_size})",
            )

        stats = self.store.run_statistics(self.run_id)
        uncollected = sum(c.con_id not in attempted for c in requested)
        policy = coll.get("validation", {})
        near_money = self.store.near_money_quotes(
            self.run_id, float(policy.get("near_money_pct", 0.05))
        )
        status, error, validation = validate_run(
            stats,
            len(requested),
            fatal,
            self.discovery_errors,
            policy,
            uncollected=uncollected,
            near_money=near_money,
        )
        if status == "ok" and summary.get("unpriced_futures"):
            status = "partial"
        try:  # diagnostic beside the unchanged acceptance rule (options/quote_quality.py); never fails the run
            from .quote_quality import assess

            with self.store.read() as db:
                validation["quote_quality"] = assess(
                    db,
                    self.run_id,
                    float(policy.get("near_money_pct", 0.05)),
                    float(policy.get("min_near_money_quote_share", 0)),
                    interrupted=bool(fatal) or uncollected > 0,
                    discovery_errors=self.discovery_errors,
                )
        except Exception as exc:
            validation["quote_quality"] = dict(error=f"{type(exc).__name__}: {exc}")
        level = (
            "error"
            if not validation["passed"]
            else "warning"
            if validation["warning"]
            else "info"
        )
        self.event(
            "validate",
            level,
            f"{status}: "
            + (validation["reason"] or validation["warning"] or "snapshot accepted"),
            context=validation,
        )
        self.store.update_run(
            self.run_id,
            status=status,
            finished_at=iso(self.clock()),
            error=error,
            **stats,
        )
        summary.update(stats, status=status, validation=validation)
        if error:
            summary["error"] = error

    def _underlying_refs(self, captured_at, con_ids):
        refs = {}
        for con_id, result in self.gateway.underlying_quotes().items():
            if con_id not in con_ids:
                continue
            quote = future_fields(result.raw or {})
            price, source = reference_price(quote)
            quote_id = self.store.insert_underlying_quote(
                self.run_id,
                con_id,
                iso(result.captured_at or captured_at),
                quote,
                result.raw,
            )
            refs[con_id] = dict(id=quote_id, price=price, source=source)
        return refs

    def _batch(self, batch, ids, td, attempt, wait):
        """Returns the contracts to retry, or None when the whole batch hit a session failure. Sets
        ``stalled`` when every contract came back empty without any IBKR error."""
        self.stalled = False
        try:
            results = self.gateway.snapshot(
                [c.con_id for c in batch],
                self.config["collection"]["option_generic_ticks"],
                wait,
            )
        except GatewayError as exc:
            self.event("market_data", "error", f"batch failed: {exc}")
            self._save_failed(batch, ids, td, attempt, str(exc))
            self._report(batch, Counter(failed=len(batch)), len(batch))
            return None
        # One urgent transaction per batch (underlying quotes, events, observations): the store's own writes join it.
        with self.store.write(priority="urgent"):
            for error in self.gateway.drain_session_errors():
                self.event(
                    "market_data",
                    "warning",
                    error.get("message", ""),
                    code=error.get("code"),
                )
            try:
                refs = self._underlying_refs(
                    self.clock(), {c.underlying_con_id for c in batch}
                )
            except GatewayError as exc:
                self.event("underlying", "error", str(exc))
                refs = {}
            rows, retry, problems = [], [], {}
            band = self.config["collection"].get("retry_missing_quotes_pct")
            for contract in batch:
                result = results.get(contract.con_id)
                row = observation_row(
                    self.run_id,
                    contract,
                    ids[contract.con_id],
                    result,
                    td,
                    refs.get(contract.underlying_con_id),
                    attempt,
                    self.config["collection"].get("raw_storage", "residual"),
                )
                rows.append(row)
                codes = set(row.get("error_codes") or [])
                for code in codes:
                    problems.setdefault(
                        code, [0, row.get("error_message"), contract.con_id]
                    )[0] += 1
                if (
                    row["status"] == "failed"
                    and not (codes & PERMISSION_CODES)
                    or codes & RETRYABLE_CODES
                    or missing_quote_near_money(row, contract.strike, band)
                    or missing_open_interest(row)
                ):
                    retry.append(contract)
            self.stalled = (
                bool(rows)
                and all(r["status"] == "failed" for r in rows)
                and not problems
            )
            if self.stalled:
                # Tickers that stay empty without any IBKR error (seen mid-run on 2026-10-12): recorded so a
                # silent data stop is visible in the run events; the contracts are retried in the next pass.
                self.event(
                    "market_data",
                    "warning",
                    f"batch returned no market data for any of {len(rows)} contracts "
                    "and no IBKR error",
                )
            for code, (
                count,
                message,
                con_id,
            ) in problems.items():  # one event per code per batch
                self.event(
                    "market_data",
                    "warning",
                    f"{count} contracts: {message}",
                    con_id=con_id,
                    code=code,
                )
            self.store.save_observations(rows)
        self._report(batch, Counter(r["status"] for r in rows), len(retry))
        return retry

    def _report(self, batch, counts, retry):
        p = getattr(self, "progress", None)
        if not p:
            return
        p["done"] += len(batch)
        p["counts"].update(counts)
        elapsed = (self.clock() - p["started"]).total_seconds()
        eta = elapsed / p["done"] * (p["total"] - p["done"]) if p["done"] else 0
        prefix = f"pass {p['attempt']} " if p.get("attempt", 1) > 1 else ""
        log.info(
            "[%sbatch %s/%s] %s",
            prefix,
            p.get("number"),
            p["batches"],
            describe_batch(batch, p["names"]),
        )
        log.info(
            "    batch: complete %s, partial %s, failed %s%s | total %s/%s (%.0f%%): complete %s, partial %s, "
            "failed %s | elapsed %s, ETA %s",
            counts["complete"],
            counts["partial"],
            counts["failed"],
            f", retry {retry}" if retry else "",
            p["done"],
            p["total"],
            100.0 * p["done"] / max(1, p["total"]),
            p["counts"]["complete"],
            p["counts"]["partial"],
            p["counts"]["failed"],
            clock_text(elapsed),
            clock_text(eta),
        )

    def _save_failed(self, batch, ids, td, attempt, message):
        rows = [
            observation_row(
                self.run_id,
                c,
                ids[c.con_id],
                MarketDataResult(
                    c.con_id, None, [{"code": None, "message": message}], self.clock()
                ),
                td,
                None,
                attempt,
            )
            for c in batch
        ]
        self.store.save_observations(rows)


def discover_catalog(
    gateway, store, config, symbol, *, months=None, dry_run=False, clock=None
):
    """Contract identities only (futures + every listed FOP of the nearest ``months`` futures): no market
    data and no snapshot run. Lets the manual portfolio select contracts that are not collected (e.g. MCL)."""
    spec = underlying_settings(symbol, config["underlyings"][symbol])
    if months is not None:
        spec["months"] = months
    clock = clock or (lambda: datetime.now(timezone.utc))
    started = clock()
    today = started.astimezone(NEW_YORK).date()
    summary = dict(
        job="catalog",
        symbol=symbol,
        started_at=iso(started),
        dry_run=dry_run,
        status="running",
    )
    try:
        gateway.connect()
        summary["account_mode"] = gateway.account_mode
        selected = select_futures(
            gateway.futures(spec),
            spec.get("months"),
            today,
            spec.get("future_trading_class"),
        )
        if not selected:
            raise GatewayError(
                f"No unexpired {spec['symbol']} futures discovered on {spec['exchange']}"
            )
        summary["futures"] = [f.local_symbol for f in selected]
        discovered, errors = {}, []
        for month in option_months(selected, today):
            try:
                for c in gateway.option_contracts(spec, month):
                    discovered.setdefault(c.con_id, c)
            except GatewayError as exc:
                errors.append(f"{month}: {exc}")
        groups, _ = group_contracts(discovered.values(), selected)
        groups = {
            k: [c for c in v if eligible(c, spec, today)] for k, v in groups.items()
        }
        groups = {k: v for k, v in groups.items() if v}
        declared = {(k[1], k[2]): len({c.strike for c in v}) for k, v in groups.items()}
        summary.update(
            contracts_discovered=len(discovered),
            expiries=len(groups),
            contracts_qualified=sum(len(v) for v in groups.values()),
            expiry_detail=[
                dict(
                    future=next(f.local_symbol for f in selected if f.con_id == k[0]),
                    trading_class=k[1],
                    expiry=k[2],
                    contracts=len(v),
                )
                for k, v in groups.items()
            ],
        )
        if not dry_run:
            store.upsert_futures(selected, iso(clock()))
            _, conflicts = store.upsert_option_contracts(groups, declared, iso(started))
            errors += [f"conId {c.con_id}: {reason}" for c, reason in conflicts]
        summary["status"] = "dry_run" if dry_run else "partial" if errors else "ok"
        if errors:
            summary["error"] = "; ".join(errors[:5])
    except GatewayError as exc:
        summary.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        gateway.close()
    return summary
