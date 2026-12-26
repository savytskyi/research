"""Historical and price-profile gamma queries (mixed into service.OptionsAnalytics).

gamma_price_profile    static-IV Black-76 gamma profile over hypothetical futures prices, zero
                       crossings of the signed proxy, gross peaks/zones (one snapshot)
gamma_compare          current vs previous / 1W / 1M / custom: summary and per-strike changes
gamma_contributions    contribution of each future to the total, and of each option expiry to its future
gamma_term_structure   one snapshot across futures maturities (rank + actual contract)
gamma_series           contract view (one actual future) or rank view (rolling, with roll markers)
gamma_wall_history     call / put / gross walls through time
gamma_flip_history     signed-GEX zero level (gamma_flip_proxy) through time
gamma_heatmap          date x strike layers for one future (all or one option expiry)
gamma_attribution      why gamma changed: OI vs repricing (price / IV / time), listings, expiries

See the Gamma / GEX routes in ``docs/options-api.md`` for definitions, units and methodology.
"""

from datetime import date

import numpy as np

from ..rates import growth_factor, rate_at
from . import comparison
from . import dealer_scenarios as ds
from . import gamma_calendar as gc
from . import gamma as g
from . import gamma_history as h
from . import gamma_profile as gp
from . import gamma_store as store
from .session import Session
from .snapshots import resolve_expiry, resolve_future

COMPARABLE_MEASURES = (
    comparison.GAMMA_FIELDS | comparison.DELTA_FIELDS | {"open_interest"}
)

COMPARE_LEVELS = ("total", "future", "expiry")
HEATMAP_METRICS = (
    "gross_gamma_exposure",
    "signed_gex_proxy",
    "call_gross_gamma_exposure",
    "put_gross_gamma_exposure",
    "gamma_oi",
    "call_gamma_oi",
    "put_gamma_oi",
    "open_interest",
    "delta_oi",
    "gross_gamma_exposure_change",
    "signed_gex_proxy_change",
    "gamma_oi_change",
)
SERIES_VIEWS = ("contract", "rank", "total")


class GammaHistoryQueries:
    """Requires ``self.db``, ``self.settings``, ``self.rates`` and GammaQueries (OptionsAnalytics)."""

    # Settings ------------------------------------------------------------------------------------
    def profile_settings(self, **changes):
        s = self.settings
        base = dict(
            grid=s.profile_grid,
            range_pct=s.profile_range_pct,
            step_pct=s.profile_step_pct,
            range_abs=s.profile_range_abs,
            step_abs=s.profile_step_abs,
            iv_model=s.profile_iv_model,
            min_hours_to_expiry=s.profile_min_hours_to_expiry,
            zone_share=s.profile_zone_share,
            regime_neutral_ratio=s.gamma_regime_neutral_ratio,
            move=s.gex_move,
            symbol=s.symbol,
            option_trading_class=s.term_option_trading_class,
            discounting=s.discounting,
        )
        return gp.ProfileSettings(
            **dict(base, **{k: v for k, v in changes.items() if v is not None})
        )

    def _rate(self, run):
        # The rate provider reads a different database. Release the options
        # reader before acquiring another light connection slot.
        if isinstance(self.db, Session):
            self.db.release()
        return rate_at(
            self.rates,
            gc.parse_time(run.get("captured_at")),
            0.25,
            on_date=date.fromisoformat(run["trading_date"]),
        )

    def _neutral(self):
        return self.settings.gamma_regime_neutral_ratio

    # Selection -----------------------------------------------------------------------------------
    def _select(
        self,
        symbol,
        level,
        future,
        rank,
        expiry,
        trading_class,
        *,
        run_id,
        as_of,
        scope,
    ):
        """(current run, selection dict, reason). A rank is resolved to its actual contract at the
        current snapshot; the current snapshot is the latest in-scope run holding the selection."""
        if level not in COMPARE_LEVELS:
            raise ValueError(f"level must be one of {COMPARE_LEVELS}")
        if level != "total" and future is None and rank is None:
            raise ValueError("future or rank is required below level total")
        if level == "expiry" and expiry is None:
            raise ValueError("expiry is required for level expiry")
        if run_id is not None:
            runs = store.snapshot_runs(self.db, symbol, run_ids=[int(run_id)])
            current = runs[0] if runs else None
        else:
            current = store.resolve_run(
                self.db, symbol, "current", scope=scope, as_of=as_of
            )["snapshot"]
            current = (
                store.snapshot_runs(self.db, symbol, run_ids=[current["run_id"]])[0]
                if current
                else None
            )
        known = store.known_futures(self.db, symbol)
        con_id = None
        if future is not None:
            con_id = resolve_future(self.db, future)["con_id"]
        elif rank is not None:
            if current is None:
                return None, None, "no completed snapshot"
            by_rank = {
                r: c
                for c, r in g.contract_ranks(known, current["trading_date"]).items()
            }
            con_id = by_rank.get(int(rank))
            if con_id is None:
                return (
                    None,
                    None,
                    f"no contract holds rank {rank} at the current snapshot",
                )
        expiry_id = (
            resolve_expiry(self.db, con_id, expiry, trading_class)["id"]
            if level == "expiry"
            else None
        )
        sel = dict(
            level=level,
            future_con_id=con_id if level != "total" else None,
            expiry_id=expiry_id,
            futures=[con_id] if level != "total" else None,
            expiry_ids=[expiry_id] if expiry_id else None,
            requested_rank=rank,
        )
        if (
            run_id is None and level != "total"
        ):  # latest run that actually holds the selection
            found = store.resolve_run(
                self.db,
                symbol,
                "current",
                scope=scope,
                as_of=as_of,
                futures=sel["futures"],
                expiry_ids=sel["expiry_ids"],
            )["snapshot"]
            current = (
                store.snapshot_runs(self.db, symbol, run_ids=[found["run_id"]])[0]
                if found
                else None
            )
        if current is None:
            return None, sel, "no completed snapshot holding the selection"
        if con_id is not None:
            ranks = g.contract_ranks(known, current["trading_date"])
            sel["contract"] = next(
                x["local_symbol"] for x in known if x["con_id"] == con_id
            )
            sel["contract_rank_at_current"] = ranks.get(con_id)
        return current, sel, None

    def _rows(self, symbol, run_id, sel, move):
        rows = store.snapshot_rows(
            self.db,
            run_id,
            symbol,
            futures=sel["futures"] if sel else None,
            expiry_ids=sel["expiry_ids"] if sel else None,
        )
        return [g.measure(r, move) for r in rows]

    def _summary(self, rows, level, settings):
        """Summary of the selection; strike profile only on a single price axis."""
        if not rows:
            return None
        return g.summarize(rows, settings=settings, with_strikes=level != "total")

    # 7-11. Price profile -------------------------------------------------------------------------
    def _price_profile(
        self,
        symbol,
        run,
        settings,
        *,
        con_ids=None,
        expiries=None,
        trading_classes=None,
    ):
        rows = store.snapshot_rows(
            self.db,
            run["run_id"],
            symbol,
            futures=sorted(con_ids) if con_ids else None,
            trading_classes=trading_classes,
        )
        if expiries is not None:
            rows = [r for r in rows if r["option_expiry"] in {str(e) for e in expiries}]
        measured = [g.measure(r, settings.move) for r in rows]
        rate = self._rate(run)
        inputs = gp.prepare(measured, settings, rate)
        result = dict(meta=gp.meta(settings, rate, inputs.rows), total=None, futures=[])
        if not measured:
            return result
        known = store.known_futures(self.db, symbol)
        ranks = g.contract_ranks(known, run["trading_date"])
        by_future = {}
        for r in measured:
            by_future.setdefault(r["future_con_id"], []).append(r)
        references = {
            c: g._mean(r.get("future_price") for r in rs) for c, rs in by_future.items()
        }
        references = {c: p for c, p in references.items() if p}
        for con_id, rs in by_future.items():
            if con_id not in references:
                continue
            first, rank = rs[0], ranks.get(con_id)
            profile = gp.future_profile(
                inputs, con_id, references[con_id], rs, settings
            )
            result["futures"].append(
                dict(
                    future_con_id=con_id,
                    future=first["future"],
                    actual_contract=first["future"],
                    future_expiry=first["future_expiry"],
                    contract_rank_at_snapshot=rank,
                    contract_rank_label=g.rank_label(rank),
                    **profile,
                )
            )
        result["futures"].sort(
            key=lambda x: (
                x["contract_rank_at_snapshot"] is None,
                x["contract_rank_at_snapshot"] or 0,
                x["future_expiry"] or "",
            )
        )
        result["total"] = gp.total_profile(inputs, references, measured, settings)
        result["total"]["excluded"] = inputs.excluded
        return result

    def gamma_dealer_scenarios(
        self,
        symbol,
        run,
        future,
        *,
        expiries=None,
        trading_classes=None,
        move=ds.DEFAULT_MOVE,
        sensitivity_shock=None,
    ):
        """Hypothetical dealer gamma scenarios A / B of ONE future at snapshot ``run`` (dealer_scenarios.py):
        net dealer gamma, dealer GEX by strike, stabilizing / destabilizing, and the futures hedge change for
        +/- ``move`` (local gamma, plus a Black-76 static-IV check). Every option is measured against its own
        underlying futures price; option and futures multipliers come from the catalog."""
        fut = resolve_future(self.db, future)
        rows = store.snapshot_rows(
            self.db,
            run["run_id"],
            symbol,
            futures=[fut["con_id"]],
            trading_classes=trading_classes,
        )
        if expiries is not None:
            rows = [r for r in rows if r["option_expiry"] in {str(e) for e in expiries}]
        settings = self.profile_settings()
        measured = [g.measure(r, settings.move) for r in rows]
        option_multipliers = sorted(
            {r["multiplier"] for r in measured if r.get("multiplier")}
        )
        futures_multiplier, source = fut.get("multiplier"), "futures_contract"
        if not futures_multiplier and len(option_multipliers) == 1:
            futures_multiplier, source = (
                option_multipliers[0],
                "option_multiplier",
            )  # one option -> one future
        result = dict(
            future=fut["local_symbol"],
            future_con_id=fut["con_id"],
            futures_multiplier=futures_multiplier,
            futures_multiplier_source=source if futures_multiplier else None,
            option_multipliers=option_multipliers,
            method_version=ds.METHOD_VERSION,
            neutral_ratio=self._neutral(),
            pricing_model="black76",
            iv_model=settings.iv_model,
            units=ds.UNITS,
            definitions=ds.DEFINITIONS,
        )
        if not measured or not futures_multiplier:
            return dict(
                result,
                status="no_data",
                reason="no options of this future in the snapshot"
                if not measured
                else "no futures multiplier in the catalog",
            )
        rate = self._rate(run)
        evaluated = ds.evaluate(
            measured,
            futures_multiplier=futures_multiplier,
            neutral_ratio=self._neutral(),
            move=move,
            settings=settings,
            rate=rate,
            years_of=lambda r: gp.time_to_expiry(r, settings),
            sensitivity_shock=sensitivity_shock,
        )
        return dict(
            result,
            status="ok",
            reason=None,
            rate=dict(rate=rate.rate, source=rate.source, fallback=rate.fallback),
            **evaluated,
        )

    def gamma_price_profile(
        self,
        symbol="CL",
        *,
        run_id=None,
        as_of=None,
        scope="full",
        futures=None,
        ranks=None,
        expiries=None,
        trading_classes=None,
        grid=None,
        range_=None,
        step=None,
        iv_model=None,
        include_points=True,
        settings=None,
    ):
        """static-IV gamma profile of one snapshot: each future on its own price axis, plus the
        selected futures shifted together (axis = shift). ``range_``/``step`` override the grid of
        the chosen mode (percent for 'pct', price units for 'abs')."""
        overrides = dict(grid=grid, iv_model=iv_model)
        mode = grid or self.settings.profile_grid
        if range_ is not None:
            overrides["range_pct" if mode == "pct" else "range_abs"] = range_
        if step is not None:
            overrides["step_pct" if mode == "pct" else "step_abs"] = step
        settings = settings or self.profile_settings(**overrides)
        run, reason = self._gamma_run(symbol, run_id, as_of, scope)
        base = dict(
            symbol=symbol,
            selection=dict(
                futures=futures,
                ranks=ranks,
                expiries=expiries,
                trading_classes=trading_classes,
                scope=scope,
            ),
        )
        if run is None:
            return dict(
                base,
                status="no_data",
                reason=reason,
                snapshot=None,
                total=None,
                futures=[],
            )
        con_ids = self._con_ids(symbol, run, futures, ranks)
        result = self._price_profile(
            symbol,
            run,
            settings,
            con_ids=con_ids,
            expiries=expiries,
            trading_classes=trading_classes,
        )
        if not include_points:
            for item in [result["total"], *result["futures"]]:
                if item:
                    item.pop("points", None)
        status = "ok" if result["futures"] else "no_data"
        return dict(
            base,
            status=status,
            reason=None if result["futures"] else "nothing selected in this snapshot",
            snapshot=store.run_info(run),
            **result,
        )

    # Calendarized gamma surface (gamma_calendar.py) -----------------------------------------------
    def _calendar_book(self, symbol, run, con_ids, settings):
        rows = store.snapshot_rows(
            self.db, run["run_id"], symbol, futures=sorted(con_ids) if con_ids else None
        )
        measured = [g.measure(r, settings.move) for r in rows]
        futures_mult = store.multipliers(self.db, symbol)
        meta = {
            r["future_con_id"]: dict(
                contract=r["future"], future_expiry=r["future_expiry"]
            )
            for r in measured
        }
        return measured, gc.build_book(measured, settings, futures_mult, meta)

    def previous_session_run(self, symbol, run, scope="full"):
        """Latest in-scope run of an earlier trading date than ``run`` (the previous trading day's surface)."""
        for r in store.snapshot_runs(self.db, symbol, end=None):
            if r["trading_date"] < run["trading_date"] and store.in_scope(r, scope):
                return r
        return None

    def gamma_calendar(
        self,
        symbol,
        run,
        *,
        future=None,
        kind="all",
        expiry=None,
        trading_class=None,
        settings=None,
        compare=False,
        scope="full",
    ):
        """Calendarized gamma surface of snapshot ``run``: one future (``future`` conId) or every future of the
        snapshot (None, parallel % shift around the front). Returns the gamma_calendar.surface dict plus the
        book's coverage, or dict(status='no_data', reason=...)."""
        settings = settings or gc.CalendarSettings()
        profile = self.profile_settings()
        measured, book = self._calendar_book(
            symbol, run, [future] if future else None, profile
        )
        if not book.references:
            return dict(
                status="no_data",
                reason="no option of the selection has a futures price in this snapshot",
            )
        known = store.known_futures(self.db, symbol)
        ranks = g.contract_ranks(known, run["trading_date"])
        live_futures = sorted(
            {int(c) for c in book.future},
            key=lambda c: (ranks.get(c) is None, ranks.get(c) or 0),
        )
        if not live_futures:
            return dict(
                status="no_data",
                reason="no option of the selection has open interest and an IV",
            )
        axis = future if future else live_futures[0]
        selected = gc.select_kind(book, kind, expiry, trading_class)
        if selected.size == 0:
            return dict(
                status="no_data",
                reason=f"no {kind if expiry is None else expiry} options with open interest "
                f"in this snapshot",
            )
        rate = self._rate(run)
        model = gc.Model(
            discounting=profile.discounting,
            rate=rate.rate,
            move=profile.move,
            unit=settings.unit,
            iv_shift=settings.iv_shift,
        )
        captured = gc.parse_time(run["captured_at"])
        atm = gc.atm_ivs(measured, self.settings.smile_atm_band)
        term = [
            (
                (e["cutoff_epoch"] - captured.timestamp()) / gc.SECONDS_PER_YEAR,
                atm[(e["future_con_id"], e["option_expiry"], e["trading_class"])],
            )
            for e in book.expiries
            if (e["future_con_id"], e["option_expiry"], e["trading_class"]) in atm
        ]
        previous, prev_info, prev_reason = None, None, None
        if compare:
            prev_run = self.previous_session_run(symbol, run, scope)
            if prev_run is None:
                prev_reason = "no full-chain snapshot of an earlier trading date"
            else:
                _, prev_book = self._calendar_book(
                    symbol, prev_run, [future] if future else None, profile
                )
                prev_book = gc.select_kind(prev_book, kind, expiry, trading_class)
                if axis not in prev_book.references:
                    prev_reason = f"the axis future has no options in the {prev_run['trading_date']} snapshot"
                else:
                    previous = prev_book
                prev_info = store.run_info(prev_run)
        out = gc.surface(
            selected,
            axis_con_id=axis,
            model=model,
            settings=settings,
            atm_term=term,
            captured_at=captured,
            previous=previous,
        )
        observed_kept = (
            selected.observed
        )  # whole-book observed totals (before the kind filter)
        return dict(
            status="ok",
            reason=None,
            axis_con_id=axis,
            ranks={c: ranks.get(c) for c in live_futures},
            book=selected,
            measured=measured,
            model=model,
            rate=rate,
            observed=observed_kept,
            previous_snapshot=prev_info,
            comparison_reason=prev_reason,
            **out,
        )

    def _con_ids(self, symbol, run, futures, ranks):
        if futures is None and ranks is None:
            return None
        known = store.known_futures(self.db, symbol)
        con_ids = {x["con_id"] for x in known}
        if futures is not None:
            con_ids &= {resolve_future(self.db, x)["con_id"] for x in futures}
        if ranks is not None:
            by_rank = g.contract_ranks(known, run["trading_date"])
            con_ids &= {c for c, r in by_rank.items() if r in set(ranks)}
        return con_ids

    def _profiles_for(self, symbol, runs, settings=None):
        """{snapshot run id: analytics run id} of cached profiles (computed when missing)."""
        settings = settings or self.profile_settings()
        return store.ensure_profiles(
            self.db,
            symbol,
            runs,
            settings,
            self._rate,
            lambda run: self._price_profile(symbol, run, settings),
        )

    # 1. Comparisons ------------------------------------------------------------------------------
    def gamma_compare(
        self,
        symbol="CL",
        *,
        level="future",
        future=None,
        rank=None,
        expiry=None,
        trading_class=None,
        compare=("prior", "previous", "1w", "1m"),
        custom=None,
        as_of=None,
        run_id=None,
        scope="full",
        with_strikes=True,
    ):
        """Current snapshot vs each comparison (presets and an optional ``custom`` date / time).

        Every comparison names the snapshot it actually used; a comparison with no qualifying
        snapshot is 'no_data' (never filled). Comparisons are on the SAME actual contract: a rank
        selects its contract at the current snapshot, and ``contract_rank_at_base`` shows where
        that contract stood then."""
        settings = self.gamma_settings()
        current, sel, reason = self._select(
            symbol,
            level,
            future,
            rank,
            expiry,
            trading_class,
            run_id=run_id,
            as_of=as_of,
            scope=scope,
        )
        result = dict(
            symbol=symbol,
            selection=sel,
            definitions=g.DEFINITIONS,
            units=g.UNITS,
            regime_neutral_ratio=self._neutral(),
        )
        if current is None:
            return dict(
                result, status="no_data", reason=reason, current=None, comparisons={}
            )
        now_rows = self._rows(symbol, current["run_id"], sel, settings.move)
        now = self._summary(now_rows, level, settings)
        if now is None:  # e.g. an explicit run_id that does not hold the selection
            return dict(
                result,
                status="no_data",
                reason="the current snapshot holds nothing of the selection",
                current=dict(snapshot=store.run_info(current), summary=None),
                comparisons={},
            )
        known = store.known_futures(self.db, symbol)
        presets = [(p, p) for p in compare] + (
            [("custom", custom)] if custom is not None else []
        )
        comparisons = {}
        for key, preset in presets:
            res = store.resolve_run(
                self.db,
                symbol,
                preset,
                scope=scope,
                current=current,
                futures=sel["futures"],
                expiry_ids=sel["expiry_ids"],
            )
            entry = dict(resolution=res, summary=None, changes=None, strikes=None)
            if res["snapshot"] is not None:
                base_rows = self._rows(
                    symbol, res["snapshot"]["run_id"], sel, settings.move
                )
                base = self._summary(base_rows, level, settings)
                matched = comparison.pairs(now_rows, base_rows, current["captured_at"])
                changes = h.summary_changes(now, base)
                gamma_pairs, gamma_exclusions = comparison.qualified(
                    matched, "gross_gamma_exposure"
                )
                paired_summaries = [
                    self._summary([pair[i] for pair in gamma_pairs], level, settings)
                    for i in (0, 1)
                ]
                for field in changes:
                    measure, right = comparison.measure_field(field)
                    if measure in COMPARABLE_MEASURES:
                        changes[field].update(
                            comparison.change(matched, measure, right)
                        )
                    elif field != "future_price":
                        paired = h.summary_changes(*paired_summaries, fields=(field,))[
                            field
                        ]
                        changes[field].update(
                            comparable_current=paired["current"],
                            comparable_base=paired["base"],
                            change=paired["change"],
                            pct=paired["pct"],
                            flag=paired["flag"],
                            coverage=dict(
                                compared=len(gamma_pairs), excluded=gamma_exclusions
                            ),
                        )
                entry.update(
                    summary=_compact_summary(base, self._neutral()), changes=changes
                )
                if sel["future_con_id"] is not None:
                    entry["contract_rank_at_base"] = g.contract_ranks(
                        known, res["snapshot"]["trading_date"]
                    ).get(sel["future_con_id"])
                if with_strikes and level != "total":
                    entry["strikes"] = h.strike_changes(
                        (now or {}).get("strikes"), (base or {}).get("strikes")
                    )
                    pairs_by_strike = comparison.by_strike(matched)
                    for row in entry["strikes"]:
                        row["comparison_coverage"] = {}
                        for field in h.STRIKE_COMPARED:
                            measure, right = comparison.measure_field(field)
                            delta = comparison.change(
                                pairs_by_strike[row["strike"]], measure, right
                            )
                            row[f"{field}_change"] = delta["change"]
                            row["comparison_coverage"][field] = delta["coverage"]
            comparisons[key] = entry
        return dict(
            result,
            status="ok",
            current=dict(
                snapshot=store.run_info(current),
                summary=_compact_summary(now, self._neutral()),
            ),
            comparisons=comparisons,
        )

    # 4-5. Contributions --------------------------------------------------------------------------
    def gamma_contributions(
        self,
        symbol="CL",
        *,
        run_id=None,
        as_of=None,
        scope="full",
        top=None,
        expiry_top=None,
    ):
        """Contribution of each actual future to the total, and of each REAL option expiry to its
        future: absolute value, share of the (signed) total and share of the absolute sum."""
        run, reason = self._gamma_run(symbol, run_id, as_of, scope)
        if run is None:
            return dict(symbol=symbol, status="no_data", reason=reason, snapshot=None)
        rows = store.snapshot_rows(self.db, run["run_id"], symbol)
        profile = g.build_profile(
            rows,
            store.known_futures(self.db, symbol),
            run["trading_date"],
            settings=self.gamma_settings(),
            with_strikes=False,
        )
        parts = [
            dict(
                x["all_expiries"],
                key=dict(
                    future=x["future"],
                    future_con_id=x["future_con_id"],
                    contract_rank=x["contract_rank_at_snapshot"],
                    contract_rank_label=x["contract_rank_label"],
                ),
            )
            for x in profile["futures"]
        ]
        by_expiry = {}
        for x in profile["futures"]:
            expiry_parts = [
                dict(
                    e,
                    key=dict(
                        expiry_id=e["expiry_id"],
                        option_expiry=e["option_expiry"],
                        trading_class=e["trading_class"],
                        expiry_kind=h.expiry_kind(e["trading_class"]),
                        label=f"{e['option_expiry']} {e['trading_class']}",
                    ),
                )
                for e in x["expiries"]
            ]
            by_expiry[x["future"]] = dict(
                future_con_id=x["future_con_id"],
                contract_rank=x["contract_rank_at_snapshot"],
                coverage={e["expiry_id"]: g.coverage(e) for e in x["expiries"]},
                **h.contributions(expiry_parts, top=expiry_top),
            )
        return dict(
            symbol=symbol,
            status="ok",
            snapshot=store.run_info(run),
            measures=list(h.CONTRIBUTION_MEASURES),
            units=dict(
                g.UNITS,
                **{
                    k: h.NORMALIZED_UNITS[k]
                    for k in ("share_of_total", "share_of_absolute")
                },
            ),
            by_future=h.contributions(parts, top=top),
            by_expiry=by_expiry,
            coverage=dict(
                total=g.coverage(profile["total"]),
                by_future={
                    x["future"]: g.coverage(x["all_expiries"])
                    for x in profile["futures"]
                },
            ),
        )

    # 17-18. Term structure -----------------------------------------------------------------------
    def gamma_term_structure(
        self, symbol="CL", *, run_id=None, as_of=None, scope="full", with_profile=True
    ):
        """One snapshot across the curve: per future (rank at the snapshot AND actual contract)
        gross / signed / call / put / delta, share of the total, normalized measures, regime and,
        with_profile, the static-IV signed-GEX zero level."""
        run, reason = self._gamma_run(symbol, run_id, as_of, scope)
        if run is None:
            return dict(
                symbol=symbol, status="no_data", reason=reason, snapshot=None, rows=[]
            )
        rows = store.snapshot_rows(self.db, run["run_id"], symbol)
        profile = g.build_profile(
            rows,
            store.known_futures(self.db, symbol),
            run["trading_date"],
            settings=self.gamma_settings(),
            with_strikes=False,
        )
        oi = store.futures_open_interest(self.db, [run["run_id"]])
        mult = store.point_values(self.db, symbol)
        zero = {}
        if with_profile:
            cached = self._profiles_for(symbol, [run])
            zero = {
                p["future_con_id"]: p
                for p in store.profiles(self.db, [cached[run["run_id"]]], "future")
            }
        total = profile["total"]["gross_gamma_exposure"]
        out, cumulative = [], 0.0
        for x in profile["futures"]:
            s = x["all_expiries"]
            share = g.share(s["gross_gamma_exposure"], total)
            cumulative = cumulative + share if share is not None else cumulative
            out.append(
                dict(
                    contract_rank=x["contract_rank_at_snapshot"],
                    contract_rank_label=x["contract_rank_label"],
                    contract=x["future"],
                    future_con_id=x["future_con_id"],
                    future_expiry=x["future_expiry"],
                    future_price=s["future_price"],
                    **{m: s[m] for m in h.TERM_MEASURES},
                    share_of_total_gross=share,
                    cumulative_share_of_total_gross=cumulative,
                    signed_gex_ratio=gp.signed_ratio(
                        s["signed_gex_proxy"], s["gross_gamma_exposure"]
                    ),
                    gamma_regime=gp.regime(
                        s["signed_gex_proxy"],
                        s["gross_gamma_exposure"],
                        self._neutral(),
                    ),
                    normalized=h.normalized(
                        s,
                        mult.get(x["future_con_id"]),
                        oi.get((run["run_id"], x["future_con_id"])),
                    ),
                    option_expiries=x["option_expiries"],
                    coverage=g.coverage(s),
                    **h.zero_gamma_point(zero.get(x["future_con_id"])),
                )
            )
        t = profile["total"]
        return dict(
            symbol=symbol,
            status="ok",
            snapshot=store.run_info(run),
            units=dict(g.UNITS, **h.NORMALIZED_UNITS),
            total=dict({m: t[m] for m in h.TERM_MEASURES}, coverage=g.coverage(t)),
            rows=out,
        )

    # 2-3, 12-14, 16. Series ----------------------------------------------------------------------
    def gamma_series(
        self,
        symbol="CL",
        *,
        future=None,
        rank=None,
        start=None,
        end=None,
        scope="full",
        granularity="daily",
        with_profile=True,
    ):
        """Time series of one ACTUAL contract (``future``: contract view), of a rolling rank
        (``rank``: rank view, 1 = front) or of the total (neither). See gamma_history docstring."""
        if future is not None and rank is not None:
            raise ValueError(
                "pass future (contract view) or rank (rank view), not both"
            )
        if granularity not in ("daily", "snapshot"):
            raise ValueError("granularity must be 'daily' or 'snapshot'")
        view = (
            "contract"
            if future is not None
            else "rank"
            if rank is not None
            else "total"
        )
        settings = self.gamma_settings()
        con_id = (
            resolve_future(self.db, future)["con_id"] if future is not None else None
        )
        runs = [
            r
            for r in reversed(
                store.snapshot_runs(
                    self.db,
                    symbol,
                    start=start,
                    end=end,
                    futures=[con_id] if con_id else None,
                )
            )
            if store.in_scope(r, scope)
        ]
        cached = store.ensure_cached(self.db, symbol, runs, settings)
        level = "total" if view == "total" else "future"
        summaries = store.summaries(
            self.db,
            [cached[r["run_id"]] for r in runs],
            level,
            future_con_id=con_id,
            rank=rank if view == "rank" else None,
        )
        if granularity == "daily":
            summaries = h.latest_per_day(summaries)
        profiles = {}
        if with_profile and summaries:
            used = {s["snapshot_run_id"] for s in summaries}
            pcached = self._profiles_for(
                symbol, [r for r in runs if r["run_id"] in used]
            )
            for p in store.profiles(self.db, [pcached[r] for r in used], level):
                profiles[(p["snapshot_run_id"], p["future_con_id"])] = p
        oi = store.futures_open_interest(
            self.db, [s["snapshot_run_id"] for s in summaries]
        )
        mult = store.point_values(self.db, symbol)
        points = [
            h.series_point(
                s,
                profiles.get((s["snapshot_run_id"], s["future_con_id"])),
                oi.get((s["snapshot_run_id"], s["future_con_id"])),
                mult.get(s["future_con_id"]),
                self._neutral(),
            )
            for s in summaries
        ]
        rolls = h.annotate_series(points, view) if view != "total" else []
        previous_rows = None
        for point in points:
            if view == "total" or len(points) < 2:
                break
            rows = self._rows(
                symbol,
                point["snapshot_run_id"],
                dict(futures=[point["future_con_id"]], expiry_ids=None),
                settings.move,
            )
            if previous_rows is not None and not point["roll_event"]:
                matched = comparison.pairs(rows, previous_rows, point["captured_at"])
                for field in COMPARABLE_MEASURES.intersection(h.SERIES_CHANGES) | {
                    "call_gross_gamma_exposure",
                    "put_gross_gamma_exposure",
                }:
                    measure, right = comparison.measure_field(field)
                    point["change_from_previous"][field].update(
                        comparison.change(matched, measure, right)
                    )
            previous_rows = rows
        return dict(
            symbol=symbol,
            view=view,
            future=future,
            rank=rank,
            rank_label=g.rank_label(rank) if rank is not None else None,
            start=start,
            end=end,
            scope=scope,
            granularity=granularity,
            status="ok" if points else "no_data",
            snapshots=len(runs),
            rolls=rolls,
            points=points,
            regime_neutral_ratio=self._neutral(),
            units=dict(g.UNITS, **gp.UNITS, **h.NORMALIZED_UNITS),
            definitions=dict(
                g.DEFINITIONS,
                **gp.DEFINITIONS,
                view="contract = one actual futures contract through its life; rank = whichever "
                "contract held the rank at each snapshot (rolls; see rolls[])",
            ),
        )

    def gamma_wall_history(
        self,
        symbol="CL",
        *,
        future=None,
        rank=None,
        start=None,
        end=None,
        scope="full",
        granularity="daily",
    ):
        """Dominant call / put / gross gamma strikes through time, with value, distance and share."""
        s = self.gamma_series(
            symbol,
            future=future,
            rank=rank,
            start=start,
            end=end,
            scope=scope,
            granularity=granularity,
            with_profile=False,
        )
        keys = (
            "snapshot_run_id",
            "trading_date",
            "captured_at",
            "contract",
            "contract_rank",
            "future_price",
            "call_gamma_wall",
            "put_gamma_wall",
            "gross_gamma_wall",
            "largest_gross_gamma_strike",
            "roll_event",
            "old_contract",
            "new_contract",
            "coverage",
        )
        points = [
            dict(
                {k: p.get(k) for k in keys},
                moves={
                    w: p["change_from_previous"][f"{w}_strike"]
                    for w in ("call_gamma_wall", "put_gamma_wall", "gross_gamma_wall")
                },
            )
            for p in s["points"]
        ]
        return dict(
            {
                k: s[k]
                for k in (
                    "symbol",
                    "view",
                    "future",
                    "rank",
                    "status",
                    "rolls",
                    "granularity",
                )
            },
            points=points,
        )

    def gamma_flip_history(
        self,
        symbol="CL",
        *,
        future=None,
        rank=None,
        start=None,
        end=None,
        scope="full",
        granularity="daily",
    ):
        """signed_gex_zero_level (gamma_flip_proxy, static-IV profile) through time, with the price,
        the distance to it, the signed proxy at the current price and the regime."""
        s = self.gamma_series(
            symbol,
            future=future,
            rank=rank,
            start=start,
            end=end,
            scope=scope,
            granularity=granularity,
            with_profile=True,
        )
        keys = (
            "snapshot_run_id",
            "trading_date",
            "captured_at",
            "contract",
            "contract_rank",
            "future_price",
            "signed_gex_zero_level",
            "distance_to_zero_level",
            "distance_to_zero_level_pct",
            "signed_gex_zero_levels",
            "signed_gex_proxy",
            "signed_gex_at_current_model",
            "signed_gex_ratio",
            "gamma_regime",
            "profile_status",
            "roll_event",
            "old_contract",
            "new_contract",
            "coverage",
        )
        points = [
            dict(
                {k: p.get(k) for k in keys},
                zero_level_change=p["change_from_previous"]["signed_gex_zero_level"],
            )
            for p in s["points"]
        ]
        return dict(
            {
                k: s[k]
                for k in (
                    "symbol",
                    "view",
                    "future",
                    "rank",
                    "status",
                    "rolls",
                    "granularity",
                )
            },
            axis=("shift_pct" if self.settings.profile_grid == "pct" else "shift")
            if s["view"] == "total"
            else "price",
            points=points,
            definitions={
                k: gp.DEFINITIONS[k]
                for k in (
                    "signed_gex_zero_level",
                    "primary_signed_gex_zero_level",
                    "gamma_regime",
                )
            },
        )

    # 6. Heatmap ----------------------------------------------------------------------------------
    def gamma_heatmap(
        self,
        symbol="CL",
        *,
        future,
        expiry=None,
        trading_class=None,
        metrics=None,
        start=None,
        end=None,
        granularity="daily",
        scope="full",
        strike_min=None,
        strike_max=None,
    ):
        """X = snapshots of ONE actual future (latest per trading date, or every snapshot), Y = strikes,
        one layer per metric: layers[metric][y][x]. ``expiry`` restricts to one option expiry; without
        it all expiries of the future are summed per strike (one underlying, one price axis).
        *_change layers = change vs the previous column (which may precede ``start``); NULL when the
        strike is absent from either column. A strike absent from a snapshot is NULL, never 0."""
        metrics = list(metrics or HEATMAP_METRICS)
        unknown = [m for m in metrics if m not in HEATMAP_METRICS]
        if unknown or granularity not in ("daily", "snapshot"):
            raise ValueError(
                f"Unknown heatmap metric(s) {unknown} or granularity {granularity!r}"
            )
        settings = self.gamma_settings()
        con_id = resolve_future(self.db, future)["con_id"]
        expiry_id = (
            resolve_expiry(self.db, con_id, expiry, trading_class)["id"]
            if expiry is not None
            else None
        )
        sel = dict(futures=[con_id], expiry_ids=[expiry_id] if expiry_id else None)
        runs = [
            r
            for r in reversed(
                store.snapshot_runs(
                    self.db,
                    symbol,
                    end=end,
                    futures=sel["futures"],
                    expiry_ids=sel["expiry_ids"],
                )
            )
            if store.in_scope(r, scope)
        ]
        if granularity == "daily":
            runs = h.latest_per_day(
                [dict(r, snapshot_run_id=r["run_id"]) for r in runs]
            )
        first = next(
            (
                i
                for i, r in enumerate(runs)
                if start is None or r["trading_date"] >= str(start)
            ),
            len(runs),
        )
        columns = runs[first:]
        result = dict(
            symbol=symbol,
            future=future,
            future_con_id=con_id,
            expiry=expiry,
            expiry_id=expiry_id,
            metrics=metrics,
            granularity=granularity,
            units=g.UNITS,
        )
        if not columns:
            return dict(
                result, status="no_data", x=[], y=[], layers={m: [] for m in metrics}
            )
        needed = ([runs[first - 1]] if first else []) + columns
        profiles, changes, previous = {}, {}, {}
        delta_fields = [
            m.removesuffix("_change") for m in metrics if m.endswith("_change")
        ]
        prior_rows, prior_run = None, None
        for run in needed:
            run_id = run["run_id"]
            rows = self._rows(symbol, run_id, sel, settings.move)
            if delta_fields and prior_rows is not None:
                matched = comparison.pairs(rows, prior_rows, run["captured_at"])
                changes[run_id] = {
                    strike: {
                        field: comparison.change(pairs, field)["change"]
                        for field in delta_fields
                    }
                    for strike, pairs in comparison.by_strike(matched).items()
                }
            price = g._mean(r.get("future_price") for r in rows)
            profiles[run_id] = (
                price,
                {s["strike"]: s for s in g.strike_profile(rows, price)},
                g.coverage(g.totals(rows, scenarios=())),
            )
            previous[run_id] = prior_run
            prior_rows, prior_run = rows, run
        lo, hi = strike_min, strike_max
        strikes = sorted(
            {
                k
                for _, by, _ in profiles.values()
                for k in by
                if (lo is None or k >= lo) and (hi is None or k <= hi)
            }
        )
        layers = {
            m: [
                [
                    changes.get(c["run_id"], {})
                    .get(k, {})
                    .get(m.removesuffix("_change"))
                    if m.endswith("_change")
                    else profiles[c["run_id"]][1].get(k, {}).get(m)
                    for c in columns
                ]
                for k in strikes
            ]
            for m in metrics
        }
        return dict(
            result,
            status="ok",
            y=strikes,
            layers=layers,
            x=[
                dict(
                    run_id=c["run_id"],
                    trading_date=c["trading_date"],
                    captured_at=c["captured_at"],
                    future_price=profiles[c["run_id"]][0],
                    coverage=profiles[c["run_id"]][2],
                    previous_run_id=previous[c["run_id"]]["run_id"]
                    if previous[c["run_id"]]
                    else None,
                )
                for c in columns
            ],
        )

    # 15. Attribution -----------------------------------------------------------------------------
    def gamma_attribution(
        self,
        symbol="CL",
        *,
        level="future",
        future=None,
        rank=None,
        expiry=None,
        trading_class=None,
        against="previous",
        as_of=None,
        run_id=None,
        scope="full",
        measures=h.ATTRIBUTION_MEASURES,
    ):
        """Why the summed gamma changed between the current snapshot and ``against`` (a preset,
        'YYYY-MM-DD' or ISO time). See gamma_history.attribute for the exact/approximate parts."""
        unknown = [m for m in measures if m not in h.ATTRIBUTION_MEASURES]
        if unknown:
            raise ValueError(
                f"Unknown attribution measure(s) {unknown}; known: {h.ATTRIBUTION_MEASURES}"
            )
        settings = self.gamma_settings()
        psettings = self.profile_settings()
        current, sel, reason = self._select(
            symbol,
            level,
            future,
            rank,
            expiry,
            trading_class,
            run_id=run_id,
            as_of=as_of,
            scope=scope,
        )
        result = dict(
            symbol=symbol,
            selection=sel,
            against=against,
            methodology=ATTRIBUTION_METHOD,
            units=g.UNITS,
        )
        if current is None:
            return dict(
                result,
                status="no_data",
                reason=reason,
                current=None,
                base=None,
                measures={},
            )
        res = store.resolve_run(
            self.db,
            symbol,
            against,
            scope=scope,
            current=current,
            futures=sel["futures"],
            expiry_ids=sel["expiry_ids"],
        )
        result.update(current=store.run_info(current), base=res)
        if res["snapshot"] is None:
            return dict(result, status="no_data", reason=res["reason"], measures={})

        def load(run):
            rows = self._rows(symbol, run["run_id"], sel, settings.move)
            for r in rows:
                r["years"] = (
                    gp.time_to_expiry(r, psettings) if r.get("captured_at") else None
                )
            return rows

        now_rows, base_rows = load(current), load(res["snapshot"])
        rate = self._rate(current)
        discount = lambda years: np.array(
            [1.0 / growth_factor(psettings.discounting, rate.rate, t) for t in years]
        )
        out = {}
        for m in measures:
            buckets, split, split_rows, coverage, comparable_now, comparable_base = (
                h.attribute(
                    now_rows,
                    base_rows,
                    measure=m,
                    current_snapshot=current,
                    discount=discount,
                    move=settings.move,
                )
            )
            total_now, total_base = (
                g._sum(r.get(m) for r in now_rows)[0],
                g._sum(r.get(m) for r in base_rows)[0],
            )
            change = h.f.change(comparable_now, comparable_base)
            explained = sum(buckets.values())
            out[m] = dict(
                current=total_now,
                base=total_base,
                change=change,
                comparable_current=comparable_now,
                comparable_base=comparable_base,
                coverage=coverage,
                components={
                    k: dict(
                        value=v if coverage["compared"] else None,
                        rows=coverage["compared"],
                        share_of_change=v / change if change else None,
                    )
                    for k, v in buckets.items()
                },
                repricing_split=split,
                repricing_split_rows=split_rows,
                identity_error=change - explained if change is not None else None,
            )
        return dict(
            result,
            status="ok",
            rate=dict(rate=rate.rate, source=rate.source, fallback=rate.fallback),
            measures=out,
        )


ATTRIBUTION_METHOD = dict(
    matching="Options are matched by IBKR option conId (same actual option in both snapshots).",
    exact_components="Comparable change = OI change + repricing. Observed totals include all available rows.",
    oi_change="(OI_now - OI_base) x exposure per contract at the CURRENT Greeks and F: the base OI re-valued with "
    "current Greeks, i.e. what OI alone changed.",
    repricing="OI_base x (exposure per contract now - at base): Greek / price driven, OI held at the base.",
    repricing_split="APPROXIMATE. Black-76 recomputation with each option's IV, time to expiry and F of each "
    "snapshot; Shapley values over future_price, implied_volatility and time_to_expiry (every order "
    "of applying the three changes averaged). model_residual = observed repricing - the model terms "
    "(IBKR model vs Black-76, rate changes). unsplit_repricing = rows without IV/T on a side.",
    coverage="One-sided contracts and incompatible or missing inputs are counted by exclusion reason.",
)


def _compact_summary(summary, neutral):
    if summary is None:
        return None
    keys = h.COMPARED + (
        "contracts",
        "with_gamma",
        "with_oi",
        "gross_gamma_exposure_count",
    )
    out = {k: summary.get(k) for k in keys}
    price, gross = summary.get("future_price"), summary.get("gross_gamma_exposure")
    out.update(
        call_gamma_wall=h.wall_point(summary.get("call_gamma_wall"), price, gross),
        put_gamma_wall=h.wall_point(summary.get("put_gamma_wall"), price, gross),
        gross_gamma_wall=h.wall_point(summary.get("gross_gamma_wall"), price, gross),
        signed_gex_ratio=gp.signed_ratio(
            summary.get("signed_gex_proxy"), summary.get("gross_gamma_exposure")
        ),
        gamma_regime=gp.regime(
            summary.get("signed_gex_proxy"),
            summary.get("gross_gamma_exposure"),
            neutral,
        ),
    )
    return out
