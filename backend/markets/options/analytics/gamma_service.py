"""Gamma / GEX query surface of OptionsAnalytics (mixed into service.OptionsAnalytics).

gamma_profile  one snapshot run: total -> per future (rank at the snapshot) -> per option expiry
               -> strike profile, with scenarios, concentration, walls and clusters (dynamic)
gamma_history  cached per-run summaries over time for a total, a future, a rank or an expiry
"""

from . import gamma as g
from . import gamma_store as store
from . import queries
from .snapshots import resolve_future, utc_timestamp

LEVELS = ("total", "future", "expiry")


def _meta(settings, scenarios):
    return dict(
        method_version=g.METHOD_VERSION,
        move=settings.move,
        units=g.UNITS,
        definitions=g.DEFINITIONS,
        scenarios=[g.scenario_info(s) for s in scenarios],
        default_scenario=g.DEFAULT_SCENARIO,
    )


def _run_info(run):
    return {
        k: run[k]
        for k in (
            "run_id",
            "trading_date",
            "captured_at",
            "first_captured_at",
            "expiries",
            "run_status",
            "scope",
        )
    }


class GammaQueries:
    """Requires ``self.db`` and ``self.settings.gex_move`` (OptionsAnalytics)."""

    def gamma_settings(self, **changes):
        return g.GammaSettings(**dict(dict(move=self.settings.gex_move), **changes))

    def _scenarios(self, names):
        if names is None:
            return list(g.SCENARIOS.values())
        unknown = [n for n in names if n not in g.SCENARIOS]
        if unknown:
            raise ValueError(
                f"Unknown gamma scenario(s) {unknown}; known: {', '.join(g.SCENARIOS)}"
            )
        return [g.SCENARIOS[n] for n in names]

    def _gamma_run(self, symbol, run_id, as_of, scope):
        if scope not in store.SCOPES:
            raise ValueError(f"scope must be one of {store.SCOPES}")
        if run_id is not None:
            runs = store.snapshot_runs(self.db, symbol, run_ids=[int(run_id)])
            return (
                (runs[0], None)
                if runs
                else (None, f"run {run_id} has no completed {symbol} snapshot")
            )
        as_of = utc_timestamp(as_of) if as_of is not None else None
        for run in store.snapshot_runs(self.db, symbol, as_of=as_of):
            if store.in_scope(run, scope):
                return run, None
        return None, (
            f"no completed {'full-chain ' if scope == 'full' else ''}{symbol} snapshot"
            + (f" at or before {as_of}" if as_of else "")
            + (
                " (scope='any' also accepts narrowed runs such as the volatility job)"
                if scope == "full"
                else ""
            )
        )

    def gamma_snapshot(self, symbol="CL", *, run_id=None, as_of=None, scope="full"):
        """(snapshot run info, reason): ``run_id``, else the latest in-scope run at/before ``as_of`` - the
        run gamma_profile reads. Pass its run_id on to other queries so they all read one snapshot."""
        run, reason = self._gamma_run(symbol, run_id, as_of, scope)
        return (_run_info(run) if run else None), reason

    def gamma_tracked_futures(self, run_id):
        """conIds the snapshot's own collection run selected (the futures it was meant to cover); None when the
        run recorded no selection."""
        return queries.run_selected_futures(self.db, run_id)

    def gamma_missing_expiries(self, symbol, run_id, futures):
        """Expiries of ``futures`` (local symbols or conIds) that snapshot run ``run_id`` should hold but has
        no usable data for (gamma_store.missing_expiries). [] for an unknown run."""
        runs = store.snapshot_runs(self.db, symbol, run_ids=[int(run_id)])
        if not runs:
            return []
        return store.missing_expiries(
            self.db, runs[0], [resolve_future(self.db, x)["con_id"] for x in futures]
        )

    def gamma_profile(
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
        scenarios=None,
        with_strikes=True,
        with_contracts=False,
        settings=None,
    ):
        """Gamma analytics of one snapshot run.

        Selection (all optional, combined with AND): ``futures`` local symbols or conIds, ``ranks``
        contract ranks at the snapshot (1 = front), ``expiries`` option expiries YYYYMMDD,
        ``trading_classes`` (LO, LO1, ...). The total is the sum of the selected futures, each
        future's ``all_expiries`` the sum of its selected expiries; components are always returned.
        ``with_contracts`` adds each expiry's per-option measures (``option_rows``: raw gamma and its
        source, every exposure, hypothetical dealer gamma per scenario).
        """
        settings = settings or self.gamma_settings()
        chosen = self._scenarios(scenarios)
        run, reason = self._gamma_run(symbol, run_id, as_of, scope)
        result = dict(
            symbol=symbol,
            **_meta(settings, chosen),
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
                result,
                status="no_data",
                reason=reason,
                snapshot=None,
                total=None,
                futures=[],
            )
        known = store.known_futures(self.db, symbol)
        con_ids = None
        if futures is not None or ranks is not None:
            con_ids = {x["con_id"] for x in known}
            if futures is not None:
                con_ids &= {resolve_future(self.db, x)["con_id"] for x in futures}
            if ranks is not None:
                by_rank = g.contract_ranks(known, run["trading_date"])
                con_ids &= {c for c, r in by_rank.items() if r in set(ranks)}
        rows = store.snapshot_rows(
            self.db,
            run["run_id"],
            symbol,
            futures=sorted(con_ids) if con_ids is not None else None,
            trading_classes=trading_classes,
        )
        if expiries is not None:
            rows = [r for r in rows if r["option_expiry"] in {str(e) for e in expiries}]
        snapshot = _run_info(run)
        if not rows:
            return dict(
                result,
                status="no_data",
                reason="nothing selected in this snapshot",
                snapshot=snapshot,
                total=None,
                futures=[],
            )
        profile = g.build_profile(
            rows,
            known,
            run["trading_date"],
            settings=settings,
            scenarios=chosen,
            with_strikes=with_strikes,
            with_contracts=with_contracts,
        )
        return dict(result, status="ok", snapshot=snapshot, **profile)

    def gamma_history(
        self,
        symbol="CL",
        *,
        level="future",
        future=None,
        rank=None,
        expiry=None,
        trading_class=None,
        start=None,
        end=None,
        scope="full",
        settings=None,
    ):
        """Cached summaries per snapshot run, oldest first.

        level 'total': the tracked futures combined. level 'future': one actual contract (``future``)
        or a rolling rank (``rank``: whichever contract held it at each snapshot; every point names
        ``future_local_symbol`` and ``contract_rank``). level 'expiry': one option expiry of
        ``future`` (``expiry`` YYYYMMDD, ``trading_class`` when ambiguous) or of the ``rank`` future.
        """
        if level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}")
        if scope not in store.SCOPES:
            raise ValueError(f"scope must be one of {store.SCOPES}")
        if level != "total" and future is None and rank is None:
            raise ValueError("future or rank is required below level total")
        if level == "expiry" and expiry is None:
            raise ValueError("expiry is required for level expiry")
        if level != "expiry" and (expiry is not None or trading_class is not None):
            raise ValueError("expiry / trading_class apply to level expiry only")
        if future is not None and rank is not None:
            raise ValueError(
                "pass future (one actual contract) or rank (rolling), not both"
            )
        settings = settings or self.gamma_settings()
        runs = [
            r
            for r in reversed(
                store.snapshot_runs(self.db, symbol, start=start, end=end)
            )
            if store.in_scope(r, scope)
        ]
        cached = store.ensure_cached(self.db, symbol, runs, settings)
        con_id = (
            resolve_future(self.db, future)["con_id"] if future is not None else None
        )
        points = store.summaries(
            self.db,
            [cached[r["run_id"]] for r in runs],
            level,
            future_con_id=con_id,
            rank=rank if future is None else None,
            trading_class=trading_class,
            option_expiry=str(expiry) if expiry is not None else None,
        )
        return dict(
            symbol=symbol,
            level=level,
            future=future,
            rank=rank,
            expiry=expiry,
            trading_class=trading_class,
            start=start,
            end=end,
            scope=scope,
            **_meta(settings, g.SCENARIOS.values()),
            status="ok" if points else "no_data",
            snapshots=len(runs),
            points=points,
        )
