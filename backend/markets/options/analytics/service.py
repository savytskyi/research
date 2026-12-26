"""Query surface for the options analytics API (see ``docs/options-api.md``).

All results are JSON-serialisable dicts. Measures and policies come from formulas.py, snapshot
choice from snapshots.py, aggregation from queries.py (DuckDB SQL on options.duckdb).

``db`` is an options.analytics.session.Session (one request: shared reads, derived-cache writes in short separate
transactions) or a plain options.duck.Connection (a caller's transaction, or a read-only connection with
``refresh=False``).
"""

from bisect import bisect_left
from dataclasses import dataclass, replace
from datetime import date, datetime

from backend.markets.instruments import FUTURES

from ..expiration import ET, MONTHLY_CLASS, futures_last_trade
from ..rates import FixedRate
from . import formulas as f
from . import oi_changes as oc
from . import comparison, queries, snapshots
from .gamma_history_service import GammaHistoryQueries
from .gamma_service import GammaQueries
from .snapshots import PRESETS

COMPARISONS = ("prior", "previous", "1w", "1m")
COMPARED_FIELDS = (
    "open_interest",
    "gamma_oi",
    "gross_gamma_exposure",
    "signed_gex_proxy",
)
POSITION_LABELS = (
    "front",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
)
SIDES = ("calls", "puts", "combined")
STRIKE_SIDES = {"calls": "call_", "puts": "put_", "combined": ""}
HEATMAP_METRICS = (
    "oi",
    "oi_change",
    "volume",
    "volume_spike",
    "iv",
    "iv_change",
    "gamma_oi",
    "gross_gamma_exposure",
    "signed_gex_proxy",
)
# metric -> (field, direction, filter); '{against}' is the comparison preset.
RANKINGS = {
    "oi_increase": ("oi_change_{against}", "desc", lambda v: v > 0),
    "oi_decrease": ("oi_change_{against}", "asc", lambda v: v < 0),
    "oi": ("open_interest", "desc", None),
    "volume": ("volume", "desc", None),
    "volume_spike": ("volume_spike", "desc", None),
    "iv_increase": ("iv_change_{against}", "desc", lambda v: v > 0),
    "iv_decrease": ("iv_change_{against}", "asc", lambda v: v < 0),
    "gross_gamma": ("gross_gamma_exposure", "desc", None),
    "signed_gex_abs": ("signed_gex_proxy", "abs", None),
}


@dataclass(frozen=True)
class AnalyticsSettings:
    volume_lookback: int = 20  # trailing trading dates for the volume baseline
    volume_time_tolerance_minutes: float = (
        60  # baseline snapshot within this of current's session time
    )
    session_close: str = (
        "17:00"  # Globex session close, America/New_York (session-time matching)
    )
    volume_min_periods: int = 5  # fewer baseline values -> no spike ratio
    min_baseline_volume: float = (
        1.0  # baseline mean below this (contracts) -> no spike ratio
    )
    smile_atm_band: float = 0.01  # +/- moneyness band where put and call IV are blended
    gex_move: float = f.DEFAULT_GEX_MOVE
    term_option_trading_class: str = MONTHLY_CLASS["CL"]
    term_atm_window: float = 0.10  # strikes within +/-10% of F are loaded for ATM IV
    symbol: str = "CL"
    discounting: str = "premium_paid_upfront"
    profile_grid: str = "pct"  # pct: F·(1+s/100); abs: F + s
    profile_range_pct: float = 20.0
    profile_step_pct: float = 0.25
    profile_range_abs: float = 20.0
    profile_step_abs: float = 0.5
    profile_iv_model: str = "static"
    profile_min_hours_to_expiry: float = 0.0
    profile_zone_share: float = (
        0.8  # gross concentration zone: gross >= share x the profile maximum
    )
    gamma_regime_neutral_ratio: float = (
        0.05  # |signed proxy| <= ratio x gross -> near_zero
    )
    fallback_rate: float = (
        0.04  # used only without a rate provider; flagged as fallback
    )

    @classmethod
    def from_config(cls, config, symbol=None):
        volatility = config.get("volatility", {})
        values = {k: volatility[k] for k in ("discounting",) if k in volatility}
        values.update(config.get("analytics", {}))
        symbol = symbol or values.get("symbol") or cls.symbol
        values["symbol"] = symbol
        spec = config.get("underlyings", {}).get(symbol, {})
        if monthly := spec.get("monthly_option_class", MONTHLY_CLASS.get(symbol)):
            values["term_option_trading_class"] = monthly
        instrument = FUTURES.get(symbol)
        if instrument and instrument.session_close_et:
            values["session_close"] = instrument.session_close_et.strftime("%H:%M")
        values.update(spec.get("analytics", {}))
        known = {k: v for k, v in values.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def _iv_detail(row):
    """Per-contract inputs shown next to a smile point (the IV candidates, OI and volume)."""
    return dict(
        model_iv=row["model_iv"],
        bid_iv=row["bid_iv"],
        ask_iv=row["ask_iv"],
        open_interest=row["open_interest"],
        volume=row["volume"],
    )


CONTRACT_SIDES = {"call_": ("call_",), "put_": ("put_",), "": ("call_", "put_")}


def _strike_match(now, base, prefix):
    """Match the exact call/put set and feed before subtracting strike aggregates."""
    if base is None:
        return "no_base"
    for side in CONTRACT_SIDES[prefix]:
        if now[f"{side}contract_id"] != base[f"{side}contract_id"]:
            return "contract_set_mismatch"
        if now[f"{side}feed"] != base[f"{side}feed"]:
            return "source_mismatch"
    return None


def _iv_issue(now, base, prefix, now_source=None, base_source=None):
    if issue := _strike_match(now, base, prefix):
        return issue
    if not prefix and now_source != base_source:
        return "iv_right_mismatch"
    sides = (
        CONTRACT_SIDES[prefix]
        if prefix or now_source == "blend"
        else (("call_",) if now_source == "C" else ("put_",))
    )
    if any(now[f"{side}iv_source"] != base[f"{side}iv_source"] for side in sides):
        return "iv_source_mismatch"
    return None


class OptionsAnalytics(GammaQueries, GammaHistoryQueries):
    def __init__(self, db, settings=None, *, refresh=True, rates=None):
        """``rates``: a rates provider (rates.rate_provider) for the gamma price profile; without one
        the configured ``fallback_rate`` is used and every result flags it as a fallback."""
        self.db, self.settings = db, settings or AnalyticsSettings()
        self.rates = rates or FixedRate(
            self.settings.fallback_rate, "analytics_fallback"
        )
        if refresh:
            snapshots.refresh_catalog(db)

    @classmethod
    def open(cls, path, settings=None, rates=None):
        """Analytics over the options database of a legacy path / root (options/store.py), created and migrated
        when missing. ``analytics.db`` is a Session: call ``analytics.close()`` when done."""
        from ..store import OptionsStore
        from .session import Session

        store = OptionsStore(path)
        analytics = cls(Session(store), settings, rates=rates)
        analytics.store = store
        return analytics

    def close(self):
        """Release the read connection of a Session (no-op for a caller's connection)."""
        if hasattr(self.db, "release"):
            self.db.release()

    def with_settings(self, **changes):
        return OptionsAnalytics(
            self.db, replace(self.settings, **changes), refresh=False, rates=self.rates
        )

    # Identity / snapshots ----------------------------------------------------------------------
    def expiry(self, future, expiry, trading_class=None):
        return snapshots.resolve_expiry(self.db, future, expiry, trading_class)

    def _expiry(self, ref):
        return ref if isinstance(ref, dict) else self.expiry(*ref)

    def resolve(self, ref, preset="current", as_of=None):
        exp = self._expiry(ref)
        return dict(
            expiry=_expiry_info(exp),
            **snapshots.resolve(self.db, exp["id"], preset, as_of=as_of),
        )

    def snapshots(self, ref, as_of=None):
        exp = self._expiry(ref)
        return dict(
            expiry=_expiry_info(exp),
            snapshots=snapshots.resolve_presets(self.db, exp["id"], as_of=as_of),
        )

    def _context(self, exp, as_of, compare=None):
        """Preset resolutions; a ``compare`` target that is not a preset is resolved as 'custom'."""
        resolved = snapshots.resolve_presets(self.db, exp["id"], as_of=as_of)
        current = resolved["current"]["snapshot"]
        if compare is not None and compare not in PRESETS:
            resolved["custom"] = snapshots.resolve(
                self.db, exp["id"], compare, as_of=as_of, current=current
            )
        baseline, skipped = self._baseline(exp["id"], current)
        return (
            resolved,
            current,
            dict(snapshots=baseline, skipped=skipped, current=current),
        )

    def _baseline(self, expiry_id, current):
        if current is None:
            return [], []
        return snapshots.volume_baseline(
            self.db,
            expiry_id,
            current,
            lookback=self.settings.volume_lookback,
            tolerance_minutes=self.settings.volume_time_tolerance_minutes,
            close=self.settings.session_close,
        )

    def _volume_spike(self, value, values):
        mean, count = f.mean(values)
        ratio, flag = f.volume_spike(
            value,
            mean,
            count,
            min_periods=self.settings.volume_min_periods,
            min_baseline=self.settings.min_baseline_volume,
        )
        return mean, count, ratio, flag

    # Contract chain ----------------------------------------------------------------------------
    def chain(self, ref, as_of=None):
        """Every contract of the expiry in the current snapshot, with changes vs previous/1W/1M and
        the trailing volume baseline."""
        exp = self._expiry(ref)
        resolved, current, baseline = self._context(exp, as_of)
        result = dict(
            expiry=_expiry_info(exp),
            snapshots=resolved,
            baseline=_baseline_info(baseline, self.settings),
        )
        baseline = baseline["snapshots"]
        if current is None:
            return dict(result, status="no_data", contracts=[])
        comparisons = {
            p: (resolved[p]["snapshot"] or {}).get("run_id") for p in COMPARISONS
        }
        rows = queries.chain_rows(
            self.db,
            exp["id"],
            current["run_id"],
            comparisons,
            [s["run_id"] for s in baseline],
            self.settings.gex_move,
        )
        issues = self._oi_issues(
            current, {p: resolved[p]["snapshot"] for p in COMPARISONS}
        )
        return dict(
            result, status="ok", contracts=[self._contract(r, issues) for r in rows]
        )

    def _oi_issues(self, current, comparisons):
        sessions = oc.oi_sessions(self.db, [current, *comparisons.values()])
        return {
            key: oc.session_comparison(current, base, sessions)
            for key, base in comparisons.items()
        }

    def _contract(self, row, issues):
        out = {
            k: v
            for k, v in row.items()
            if not k.startswith(("oi_", "iv_", "volume_")) or k == "iv_source"
        }
        out["moneyness"] = f.moneyness(row["strike"], row["future_price"])
        out["moneyness_pct"] = f.moneyness_pct(row["strike"], row["future_price"])
        for p in COMPARISONS:
            issue = issues[p]
            if (
                not issue
                and row[f"oi_{p}"] is not None
                and row["market_data_type"] != row[f"oi_feed_{p}"]
            ):
                issue = "source_mismatch"
            oi = oc.observation_change(row["open_interest"], row[f"oi_{p}"], issue)
            iv_base = row[f"iv_{p}"]
            compatible_iv = (
                row["market_data_type"] == row[f"oi_feed_{p}"]
                and row["iv_source"] == row[f"iv_source_{p}"]
            )
            iv = f.iv_change(row["iv"], iv_base if compatible_iv else None)
            out.update(
                {
                    f"oi_{p}": row[f"oi_{p}"],
                    f"oi_change_{p}": oi["change"],
                    f"oi_change_pct_{p}": oi["pct"],
                    f"oi_change_flag_{p}": oi["flag"],
                    f"iv_{p}": row[f"iv_{p}"],
                    f"iv_change_{p}": iv["change"],
                    f"iv_change_vol_points_{p}": iv["vol_points"],
                }
            )
        mean, count = row["volume_baseline_mean"], row["volume_baseline_count"]
        ratio, flag = f.volume_spike(
            row["volume"],
            mean,
            count,
            min_periods=self.settings.volume_min_periods,
            min_baseline=self.settings.min_baseline_volume,
        )
        out.update(
            volume_baseline_mean=mean,
            volume_baseline_count=count,
            volume_spike=ratio,
            volume_spike_flag=flag,
            volume_oi=f.volume_oi_ratio(row["volume"], row["open_interest"]),
            volume_change_matched=f.change(
                row["volume"], row["volume_baseline_latest"]
            ),
        )
        return out

    # Strike level ------------------------------------------------------------------------------
    def _comparison_rows(self, exp, snap):
        return [
            dict(
                row,
                option_con_id=row["con_id"],
                expiry_id=exp["id"],
                option_expiry=exp["expiry"],
                symbol=exp["symbol"],
                future_multiplier=exp.get("future_multiplier"),
            )
            for row in queries.chain_rows(
                self.db, exp["id"], snap["run_id"], {}, [], self.settings.gex_move
            )
        ]

    def strikes(self, ref, as_of=None, compare=None):
        """Strike-level call/put/combined structures for the current snapshot.

        Comparisons: previous / 1W / 1M, plus 'custom' when ``compare`` is a date or datetime target.
        Per comparison: base OI and gamma measures (``<field>_<p>``), their changes and IV changes.
        """
        exp = self._expiry(ref)
        resolved, current, baseline = self._context(exp, as_of, compare)
        result = dict(
            expiry=_expiry_info(exp),
            snapshots=resolved,
            baseline=_baseline_info(baseline, self.settings),
        )
        baseline = baseline["snapshots"]
        if current is None:
            return dict(result, status="no_data", future_price=None, strikes=[])
        compare = {p: resolved[p]["snapshot"] for p in resolved if p != "current"}
        issues = self._oi_issues(current, compare)
        runs = (
            {current["run_id"]}
            | {s["run_id"] for s in compare.values() if s}
            | {s["run_id"] for s in baseline}
        )
        by_run = _index(
            queries.strike_rows(
                self.db, [(exp["id"], r) for r in sorted(runs)], self.settings.gex_move
            )
        )
        current_rows = self._comparison_rows(exp, current)
        matched = {
            key: comparison.by_strike(
                comparison.pairs(
                    current_rows,
                    self._comparison_rows(exp, snap),
                    current["captured_at"],
                )
            )
            for key, snap in compare.items()
            if snap
        }
        strikes = []
        for strike, row in sorted(by_run.get(current["run_id"], {}).items()):
            out = self._strike(row, current["future_price"])
            for p, snap in compare.items():
                base = by_run.get(snap["run_id"], {}).get(strike) if snap else None
                base_smile, base_source = (
                    self._strike_iv(base, snap["future_price"])
                    if base
                    else (None, None)
                )
                pairs = matched.get(p, {}).get(strike, [])
                coverage = out.setdefault("comparison_coverage", {}).setdefault(p, {})
                for prefix in ("call_", "put_", ""):
                    issue = issues[p] or _strike_match(row, base, prefix)
                    oi = oc.observation_change(
                        row[f"{prefix}open_interest"],
                        base[f"{prefix}open_interest"] if base else None,
                        issue,
                    )
                    out.update(
                        {
                            f"{prefix}oi_change_{p}": oi["change"],
                            f"{prefix}oi_change_pct_{p}": oi["pct"],
                            f"{prefix}oi_change_flag_{p}": oi["flag"],
                        }
                    )
                    for field in COMPARED_FIELDS:
                        value = base[f"{prefix}{field}"] if base else None
                        out[f"{prefix}{field}_{p}"] = value
                        if field != "open_interest":
                            _, right = comparison.measure_field(f"{prefix}{field}")
                            delta = comparison.change(pairs, field, right)
                            out[f"{prefix}{field}_change_{p}"] = delta["change"]
                            coverage[f"{prefix}{field}"] = delta["coverage"]
                for prefix, cur_iv, base_iv in (
                    ("call_", row["call_iv"], base and base["call_iv"]),
                    ("put_", row["put_iv"], base and base["put_iv"]),
                    ("", out["iv"], base_smile),
                ):
                    issue = _iv_issue(
                        row, base, prefix, out["iv_source_right"], base_source
                    )
                    iv = f.iv_change(cur_iv, base_iv if issue is None else None)
                    out.update(
                        {
                            f"{prefix}iv_change_{p}": iv["change"],
                            f"{prefix}iv_change_vol_points_{p}": iv["vol_points"],
                        }
                    )
            for prefix in ("call_", "put_", ""):
                values = [
                    past[f"{prefix}volume"]
                    for s in baseline
                    if not _strike_match(
                        row, past := by_run.get(s["run_id"], {}).get(strike), prefix
                    )
                ]
                mean, count, ratio, flag = self._volume_spike(
                    row[f"{prefix}volume"], values
                )
                out.update(
                    {
                        f"{prefix}volume_baseline_mean": mean,
                        f"{prefix}volume_baseline_count": count,
                        f"{prefix}volume_spike": ratio,
                        f"{prefix}volume_spike_flag": flag,
                        f"{prefix}volume_oi": f.volume_oi_ratio(
                            row[f"{prefix}volume"], row[f"{prefix}open_interest"]
                        ),
                    }
                )
            strikes.append(out)
        return dict(
            result,
            status="ok",
            future_price=current["future_price"],
            strikes=strikes,
            oi_issues=issues,
        )

    def _strike_iv(self, row, future_price):
        return f.smile_point(
            row["strike"],
            future_price,
            row["call_iv"],
            row["put_iv"],
            self.settings.smile_atm_band,
        )

    def _strike(self, row, future_price):
        out = {
            k: v
            for k, v in row.items()
            if k not in ("expiry_id", "run_id", "future_price")
        }
        out["iv"], out["iv_source_right"] = self._strike_iv(row, future_price)
        out["moneyness"] = f.moneyness(row["strike"], future_price)
        out["moneyness_pct"] = f.moneyness_pct(row["strike"], future_price)
        return out

    # Smile -------------------------------------------------------------------------------------
    def smile(self, ref, preset="current", as_of=None):
        """Conventional OTM smile of one snapshot (one expiry, never mixed)."""
        exp = self._expiry(ref)
        resolution = snapshots.resolve(self.db, exp["id"], preset, as_of=as_of)
        snap = resolution["snapshot"]
        result = dict(
            expiry=_expiry_info(exp),
            snapshot=resolution,
            atm_band=self.settings.smile_atm_band,
        )
        if snap is None:
            return dict(
                result,
                status="no_data",
                future_price=None,
                atm_iv=None,
                points=[],
                call_points=[],
                put_points=[],
            )
        return dict(
            result,
            status="ok",
            future_price=snap["future_price"],
            **self._smile_of(exp, snap),
        )

    def _smile_of(self, exp, snap):
        """OTM smile, per-right IV curves and ATM IV of one snapshot."""
        rows = queries.chain_rows(
            self.db, exp["id"], snap["run_id"], {}, [], self.settings.gex_move
        )
        by_strike = {}
        for r in rows:
            by_strike.setdefault(r["strike"], {})[r["right"]] = r
        price = snap["future_price"]
        points = self._smile_points(by_strike, price)
        curves = {
            right: [
                dict(
                    strike=r["strike"],
                    moneyness=f.moneyness(r["strike"], price),
                    moneyness_pct=f.moneyness_pct(r["strike"], price),
                    iv=r["iv"],
                    iv_source=r["iv_source"],
                    quoted=r["bid"] is not None and r["ask"] is not None,
                    **_iv_detail(r),
                )
                for r in rows
                if r["right"] == right and r["iv"] is not None
            ]
            for right in "CP"
        }
        return dict(
            points=points,
            call_points=curves["C"],
            put_points=curves["P"],
            atm_iv=f.interpolate_at([(p["strike"], p["iv"]) for p in points], price),
        )

    def _smile_points(self, by_strike, future_price):
        points = []
        for strike in sorted(by_strike):
            call, put = by_strike[strike].get("C"), by_strike[strike].get("P")
            iv, source = f.smile_point(
                strike,
                future_price,
                call and call["iv"],
                put and put["iv"],
                self.settings.smile_atm_band,
            )
            if iv is None:
                continue
            used = [
                r
                for r in (call, put)
                if r and (source == "blend" or r["right"] == source)
            ]
            points.append(
                dict(
                    strike=strike,
                    moneyness=f.moneyness(strike, future_price),
                    moneyness_pct=f.moneyness_pct(strike, future_price),
                    future_price=future_price,
                    iv=iv,
                    source_right=source,
                    call_iv=call and call["iv"],
                    put_iv=put and put["iv"],
                    raw={
                        r["right"]: dict(
                            iv_source=r["iv_source"],
                            tick24_iv=r["tick24_iv"],
                            bid=r["bid"],
                            ask=r["ask"],
                            quoted=r["bid"] is not None and r["ask"] is not None,
                            **_iv_detail(r),
                        )
                        for r in used
                    },
                )
            )
        return points

    # Rankings ----------------------------------------------------------------------------------
    def movers(
        self,
        ref,
        metric,
        side="combined",
        *,
        against="previous",
        limit=10,
        as_of=None,
        data=None,
    ):
        """Top ``limit`` contracts (calls/puts) or strikes (combined) by ``metric`` (see RANKINGS).

        ``data`` may be a chain() result (calls/puts) or strikes() result (combined) to avoid requerying.
        """
        if metric not in RANKINGS or side not in SIDES or against not in COMPARISONS:
            raise ValueError(f"Unknown ranking {metric!r}/{side!r}/{against!r}")
        if side == "combined":
            data = data or self.strikes(ref, as_of)
            rows = data["strikes"]
        else:
            data = data or self.chain(ref, as_of)
            rows = [
                r
                for r in data["contracts"]
                if r["right"] == ("C" if side == "calls" else "P")
            ]
        return dict(
            expiry=data["expiry"],
            metric=metric,
            side=side,
            against=against,
            status=data["status"],
            snapshot=data["snapshots"]["current"]["snapshot"],
            comparison=data["snapshots"][against]
            if "{against}" in RANKINGS[metric][0]
            else None,
            rows=rank(rows, metric, against, limit),
        )

    # History -----------------------------------------------------------------------------------
    def strike_history(self, ref, strike, right, *, start=None, end=None):
        exp = self._expiry(ref)
        rows = queries.contract_history(
            self.db,
            exp["id"],
            strike,
            right,
            start=start,
            end=end,
            move=self.settings.gex_move,
        )
        for r in rows:
            r["moneyness"] = f.moneyness(strike, r["future_price"])
        return dict(
            expiry=_expiry_info(exp),
            strike=float(strike),
            right=right,
            status="ok" if rows else "no_data",
            history=rows,
        )

    def heatmap(
        self,
        ref,
        metric,
        side="combined",
        *,
        start=None,
        end=None,
        granularity="daily",
        strike_min=None,
        strike_max=None,
    ):
        """X = snapshots (latest per trading date, or every snapshot), Y = strikes, values[y][x].

        oi_change compares with the latest snapshot of the previous trading date (OI changes once per
        day); iv_change with the previous snapshot in the series (both may precede ``start``);
        volume_spike uses each column's session-time-matched baseline (see snapshots.matched_baseline).
        """
        if (
            metric not in HEATMAP_METRICS
            or side not in SIDES
            or granularity not in ("daily", "snapshot")
        ):
            raise ValueError(f"Unknown heatmap {metric!r}/{side!r}/{granularity!r}")
        exp = self._expiry(ref)
        every = list(reversed(snapshots.all_snapshots(self.db, exp["id"], end=end)))
        daily = list(reversed(snapshots.daily_snapshots(self.db, exp["id"], end=end)))
        series = daily if granularity == "daily" else every
        first = next(
            (
                i
                for i, s in enumerate(series)
                if start is None or s["trading_date"] >= str(start)
            ),
            len(series),
        )
        columns = series[first:]
        result = dict(
            expiry=_expiry_info(exp), metric=metric, side=side, granularity=granularity
        )
        if not columns:
            return dict(result, status="no_data", x=[], y=[], values=[])
        if metric == "oi_change":
            dates = [s["trading_date"] for s in daily]
            previous = {
                c["run_id"]: (
                    daily[i - 1]
                    if (i := bisect_left(dates, c["trading_date"]))
                    else None
                )
                for c in columns
            }
        else:
            previous = dict(
                zip(
                    (s["run_id"] for s in columns),
                    [series[first - 1] if first else None] + columns[:-1],
                )
            )
        needed = {s["run_id"] for s in columns} | {
            p["run_id"] for p in previous.values() if p
        }
        windows = {}  # volume_spike: each column's session-time-matched baseline, computed once
        if metric == "volume_spike":
            dates, grouped = snapshots.by_trading_date(
                every, self.settings.session_close
            )
            for col in columns:
                windows[col["run_id"]] = snapshots.matched_baseline(
                    col,
                    dates,
                    grouped,
                    lookback=self.settings.volume_lookback,
                    tolerance_minutes=self.settings.volume_time_tolerance_minutes,
                    close=self.settings.session_close,
                )[0]
                needed |= {s["run_id"] for s in windows[col["run_id"]]}
        by_run = _index(
            queries.strike_rows(
                self.db,
                [(exp["id"], r, strike_min, strike_max) for r in sorted(needed)],
                self.settings.gex_move,
            )
        )
        prefix = STRIKE_SIDES[side]
        sessions = (
            oc.oi_sessions(self.db, [*columns, *previous.values()])
            if metric == "oi_change"
            else {}
        )
        if sessions:
            previous = {
                col["run_id"]: base
                if not oc.session_comparison(col, base, sessions)
                else None
                for col in columns
                for base in (previous[col["run_id"]],)
            }
        strikes = sorted({k for r in needed for k in by_run.get(r, {})})
        values = [
            [
                self._cell(
                    metric,
                    prefix,
                    strike,
                    col,
                    previous[col["run_id"]],
                    by_run,
                    windows.get(col["run_id"]),
                )
                for col in columns
            ]
            for strike in strikes
        ]
        keep = [i for i, line in enumerate(values) if any(v is not None for v in line)]
        return dict(
            result,
            status="ok",
            x=[
                dict(
                    run_id=c["run_id"],
                    trading_date=c["trading_date"],
                    captured_at=c["captured_at"],
                    future_price=c["future_price"],
                    completeness=snapshots.completeness(c),
                )
                for c in columns
            ],
            y=[strikes[i] for i in keep],
            values=[values[i] for i in keep],
        )

    def _cell_value(self, metric, prefix, row, future_price):
        if row is None:
            return None
        if metric in ("iv", "iv_change"):
            return (
                self._strike_iv(row, future_price)[0]
                if prefix == ""
                else row[f"{prefix}iv"]
            )
        field = {
            "oi": "open_interest",
            "oi_change": "open_interest",
            "volume_spike": "volume",
        }.get(metric, metric)
        return row[f"{prefix}{field}"]

    def _cell(self, metric, prefix, strike, col, previous, by_run, window):
        row = by_run.get(col["run_id"], {}).get(strike)
        value = self._cell_value(metric, prefix, row, col["future_price"])
        if metric in ("oi_change", "iv_change"):
            if previous is None or value is None:
                return None
            past = by_run.get(previous["run_id"], {}).get(strike)
            if metric == "oi_change" and _strike_match(row, past, prefix):
                return None
            if metric == "iv_change":
                source = self._strike_iv(row, col["future_price"])[1]
                prior_source = (
                    self._strike_iv(past, previous["future_price"])[1] if past else None
                )
                if _iv_issue(row, past, prefix, source, prior_source):
                    return None
            return f.change(
                value, self._cell_value(metric, prefix, past, previous["future_price"])
            )
        if metric == "volume_spike" and value is not None:
            values = [
                past[f"{prefix}volume"]
                for snap in window
                if not _strike_match(
                    row, past := by_run.get(snap["run_id"], {}).get(strike), prefix
                )
            ]
            return self._volume_spike(value, values)[2]
        return value

    # Overview ----------------------------------------------------------------------------------
    def overview(self, ref, as_of=None, compare="previous", top=5):
        """Expiry summary for the current snapshot: F, ATM IV, totals and put/call ratios, gamma totals,
        their changes against ``compare`` (preset or target), and the largest OI/volume/gamma strikes."""
        exp = self._expiry(ref)
        current = snapshots.latest_snapshot(self.db, exp["id"], as_of)
        resolved = {
            "current": snapshots.resolve(
                self.db, exp["id"], "current", as_of=as_of, current=current
            ),
            "comparison": snapshots.resolve(
                self.db, exp["id"], compare, as_of=as_of, current=current
            ),
        }
        result = dict(expiry=_expiry_info(exp), snapshots=resolved, compare=compare)
        if current is None:
            return dict(
                result,
                status="no_data",
                future_price=None,
                dte=None,
                atm_iv=None,
                totals=None,
                comparison=None,
                changes=None,
                top={},
            )
        base = resolved["comparison"]["snapshot"]
        pairs = [(exp["id"], s["run_id"]) for s in (current, base) if s]
        totals = {
            t["run_id"]: _totals(t)
            for t in queries.expiry_totals(self.db, pairs, self.settings.gex_move)
        }
        now = dict(
            totals.get(current["run_id"], {}),
            atm_iv=self._smile_of(exp, current)["atm_iv"],
            future_price=current["future_price"],
        )
        then = (
            dict(
                totals.get(base["run_id"], {}),
                atm_iv=self._smile_of(exp, base)["atm_iv"],
                future_price=base["future_price"],
            )
            if base
            else None
        )
        strikes = queries.strike_rows(
            self.db, [(exp["id"], current["run_id"])], self.settings.gex_move
        )
        for row in strikes:
            row.update(
                iv=self._strike_iv(row, current["future_price"])[0],
                moneyness_pct=f.moneyness_pct(row["strike"], current["future_price"]),
            )
        changes = (
            {
                k: f.change(v, then.get(k))
                for k, v in now.items()
                if not k.endswith("_count") and k != "contracts"
            }
            if then
            else None
        )
        comparison_coverage = None
        if then:
            activity, comparison_coverage = self._matched_activity(exp, current, base)
            changes.update(activity)
            matched = comparison.pairs(
                self._comparison_rows(exp, current),
                self._comparison_rows(exp, base),
                current["captured_at"],
            )
            iv_pairs, iv_exclusions = comparison.qualified(matched, "iv")
            iv_values = []
            for side, snap in enumerate((current, base)):
                by_strike = {}
                for pair in iv_pairs:
                    row = pair[side]
                    by_strike.setdefault(row["strike"], {})[row["right"]] = row
                price = snap["future_price"]
                points = self._smile_points(by_strike, price)
                iv_values.append(
                    f.interpolate_at([(p["strike"], p["iv"]) for p in points], price)
                )
            changes["atm_iv"] = f.change(*iv_values)
            comparison_coverage["atm_iv"] = dict(
                compared=len(iv_pairs), excluded=iv_exclusions
            )
            for field in changes:
                measure, right = comparison.measure_field(field)
                if measure in comparison.GAMMA_FIELDS:
                    delta = comparison.change(matched, measure, right)
                    changes[field] = delta["change"]
                    comparison_coverage[field] = delta["coverage"]
        return dict(
            result,
            status="ok",
            future_price=current["future_price"],
            atm_iv=now["atm_iv"],
            dte=_dte(exp["expiry"], current["trading_date"]),
            totals=now,
            comparison=then,
            changes=changes,
            comparison_coverage=comparison_coverage,
            top={
                metric: rank(strikes, metric, limit=top)
                for metric in ("oi", "volume", "gross_gamma")
            },
        )

    def _matched_activity(self, exp, current, base):
        issue = self._oi_issues(current, {"base": base})["base"]
        tolerance = self.settings.volume_time_tolerance_minutes
        close = self.settings.session_close
        time_gap = abs(
            snapshots.seconds_to_close(current, close)
            - snapshots.seconds_to_close(base, close)
        )
        volume_compatible = (
            base["trading_date"] < current["trading_date"]
            and base["captured_at"] < current["captured_at"]
            and (tolerance is None or time_gap <= tolerance * 60)
        )
        rows = queries.chain_rows(
            self.db,
            exp["id"],
            current["run_id"],
            {"base": base["run_id"]},
            [base["run_id"]] if volume_compatible else [],
            self.settings.gex_move,
        )
        oi = [
            r
            for r in rows
            if not issue
            and r["market_data_type"] == r["oi_feed_base"]
            and r["open_interest"] is not None
            and r["oi_base"] is not None
        ]
        volume = [
            r
            for r in rows
            if r["volume"] is not None and r["volume_baseline_latest"] is not None
        ]
        return (
            _activity_changes(oi, "open_interest", "oi_base", "put_call_oi_ratio")
            | _activity_changes(
                volume, "volume", "volume_baseline_latest", "put_call_volume_ratio"
            ),
            dict(oi=len(oi), volume=len(volume)),
        )

    # Catalog -----------------------------------------------------------------------------------
    def futures(self, symbol="CL", *, on=None):
        """Futures of ``symbol`` nearest first. ``position`` counts contracts not expired at ``on``
        (YYYY-MM-DD, default today): 1 = front. ``tracked`` = selected by the latest finished run."""
        on = _compact(on or date.today().isoformat())
        rows = queries.futures_catalog(self.db, symbol)
        tracked = queries.latest_selected_futures(self.db, symbol)
        position = 0
        for row in rows:
            row["expired"] = row["last_trade_date"] < on
            row["tracked"] = row["con_id"] in tracked
            if not row["expired"]:
                position += 1
            row["position"] = None if row["expired"] else position
            row["position_label"] = (
                "expired"
                if row["expired"]
                else (
                    POSITION_LABELS[position - 1]
                    if position <= len(POSITION_LABELS)
                    else f"{position}th"
                )
            )
        return dict(
            symbol=symbol,
            on=_dash(on),
            status="ok" if rows else "no_data",
            futures=rows,
        )

    def future(self, future):
        return snapshots.resolve_future(self.db, future)

    def expiries(self, future, *, on=None, now=None):
        """Option expiries of one future with contract counts and their latest completed snapshot."""
        fut = self.future(future)
        instant = (now or datetime.now(ET)) if on is None else None
        on = on or instant.astimezone(ET).date().isoformat()
        rows = queries.expiries_catalog(self.db, fut["con_id"])
        for row in rows:
            snap = snapshots.latest_snapshot(self.db, row["expiry_id"])
            cutoff = (
                futures_last_trade(fut["symbol"], row["trading_class"], row["expiry"])
                if instant
                else None
            )
            row.update(
                dte=_dte(row["expiry"], on),
                expired=(cutoff <= instant if cutoff else _dash(row["expiry"]) < on),
                monthly=row["trading_class"] == self.settings.term_option_trading_class,
                latest_snapshot=snap
                and dict(snap, completeness=snapshots.completeness(snap)),
            )
        return dict(
            future=fut, on=on, status="ok" if rows else "no_data", expiries=rows
        )

    def contract(self, ref, strike, right):
        exp = self._expiry(ref)
        return queries.contract(self.db, exp["id"], strike, right)

    def snapshot_list(
        self,
        ref,
        *,
        as_of=None,
        start=None,
        end=None,
        before=None,
        limit=100,
        include_unusable=False,
    ):
        """Catalogued snapshots of an expiry, newest first, with run metadata. Keyset pagination:
        ``before`` = (captured_at, run_id) of the last row of the previous page."""
        exp = self._expiry(ref)
        rows = snapshots.list_snapshots(
            self.db,
            exp["id"],
            as_of=as_of,
            start=start,
            end=end,
            before=before,
            limit=limit + 1,
            include_unusable=include_unusable,
        )
        more = len(rows) > limit
        rows = rows[:limit]
        return dict(
            expiry=_expiry_info(exp),
            snapshots=rows,
            history=snapshots.history_bounds(self.db, exp["id"], as_of),
            next_before=(rows[-1]["captured_at"], rows[-1]["run_id"]) if more else None,
        )

    # Term structure ----------------------------------------------------------------------------
    def term_structure(self, symbol="CL", *, as_of=None, scope="monthly"):
        """One row per tracked futures month (its ``term_option_trading_class`` expiry) or, with
        scope='all', per option expiry tracked by the latest run."""
        as_of = snapshots.utc_timestamp(as_of) if as_of is not None else None
        reference = self.db.execute(
            "SELECT run_id, MAX(trading_date) AS trading_date FROM option_expiry_snapshots WHERE symbol = ? AND usable = 1 "
            "AND (? IS NULL OR captured_at <= ?) GROUP BY run_id ORDER BY MAX(captured_at) DESC, run_id DESC LIMIT 1",
            (symbol, as_of, as_of),
        ).fetchone()
        if reference is None:
            return dict(
                symbol=symbol, scope=scope, status="no_data", reference=None, rows=[]
            )
        sql = (
            "SELECT e.id, e.underlying_con_id, f.local_symbol AS future, f.symbol, f.last_trade_date AS future_expiry, "
            "e.trading_class, e.expiry, COALESCE(e.multiplier, f.multiplier) AS multiplier "
            "FROM option_expiry_snapshots s JOIN option_expiries e ON e.id = s.expiry_id "
            "JOIN futures_contracts f ON f.con_id = e.underlying_con_id WHERE s.run_id = ?"
        )
        params = [reference["run_id"]]
        if scope == "monthly":
            sql += " AND e.trading_class = ?"
            params.append(self.settings.term_option_trading_class)
        expiries = [
            dict(r)
            for r in self.db.execute(
                sql + " ORDER BY f.last_trade_date, e.expiry", params
            )
        ]
        current = {
            e["id"]: snapshots.latest_snapshot(self.db, e["id"], as_of)
            for e in expiries
        }
        pairs = [(e["id"], s["run_id"]) for e in expiries if (s := current[e["id"]])]
        totals = {
            (t["expiry_id"], t["run_id"]): t
            for t in queries.expiry_totals(self.db, pairs, self.settings.gex_move)
        }
        window = self.settings.term_atm_window
        near = _index(
            queries.strike_rows(
                self.db,
                [
                    (
                        e,
                        r,
                        current[e]["future_price"] * (1 - window),
                        current[e]["future_price"] * (1 + window),
                    )
                    for e, r in pairs
                    if current[e]["future_price"]
                ],
                self.settings.gex_move,
            ),
            key="expiry_id",
        )
        rows = []
        for e in expiries:
            snap = current[e["id"]]
            row = dict(
                _expiry_info(e),
                snapshot=snap,
                status="ok" if snap else "no_data",
                stale=bool(snap and snap["trading_date"] < reference["trading_date"]),
            )
            if snap:
                t = totals.get((e["id"], snap["run_id"]), {})
                smile = [
                    (k, self._strike_iv(r, snap["future_price"])[0])
                    for k, r in sorted(near.get(e["id"], {}).items())
                ]
                row.update(
                    future_price=snap["future_price"],
                    dte=_dte(e["expiry"], snap["trading_date"]),
                    atm_iv=f.interpolate_at(
                        [p for p in smile if p[1] is not None], snap["future_price"]
                    ),
                    **_totals(t),
                )
            rows.append(row)
        return dict(
            symbol=symbol,
            scope=scope,
            status="ok",
            reference=dict(reference),
            rows=rows,
        )


_TOTAL_FIELDS = tuple(
    f"{side}{name}{suffix}"
    for name in (
        "open_interest",
        "volume",
        "gamma_oi",
        "gross_gamma_exposure",
        "signed_gex_proxy",
    )
    for side in ("call_", "put_", "")
    for suffix in ("", "_count")
)


def rank(rows, metric, against="previous", limit=10):
    field, direction, keep = RANKINGS[metric]
    field = field.format(against=against)
    candidates = [
        r for r in rows if r.get(field) is not None and (keep is None or keep(r[field]))
    ]
    if direction == "asc":
        candidates.sort(key=lambda r: (r[field], r["strike"]))
    else:
        magnitude = abs if direction == "abs" else (lambda v: v)
        candidates.sort(key=lambda r: (-magnitude(r[field]), r["strike"]))
    return [
        dict(r, rank=i + 1, rank_value=r[field])
        for i, r in enumerate(candidates[:limit])
    ]


def _index(rows, key="run_id"):
    out = {}
    for r in rows:
        out.setdefault(r[key], {})[r["strike"]] = r
    return out


def _dash(yyyymmdd):
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"


def _compact(iso_date):
    return str(iso_date)[:10].replace("-", "")


def _dte(expiry, trading_date):
    return (
        date.fromisoformat(_dash(expiry)) - date.fromisoformat(str(trading_date)[:10])
    ).days


def _activity_changes(rows, field, base, ratio):
    totals = {
        side: (sum(r[field] for r in selected), sum(r[base] for r in selected))
        for side, right in (("call", "C"), ("put", "P"))
        if (selected := [r for r in rows if r["right"] == right])
    }
    out = {
        f"{side}_{field}": f.change(*totals.get(side, (None, None)))
        for side in ("call", "put")
    }
    out[field] = sum(r[field] - r[base] for r in rows) if rows else None
    out[ratio] = (
        f.change(
            *(
                f.put_call_ratio(put, call)
                for put, call in zip(totals["put"], totals["call"])
            )
        )
        if len(totals) == 2
        else None
    )
    return out


def _totals(t):
    out = {k: t.get(k) for k in _TOTAL_FIELDS}
    out.update(
        contracts=t.get("contracts"),
        put_call_oi_ratio=f.put_call_ratio(
            t.get("put_open_interest"), t.get("call_open_interest")
        ),
        put_call_volume_ratio=f.put_call_ratio(
            t.get("put_volume"), t.get("call_volume")
        ),
    )
    return out


def _expiry_info(exp):
    return dict(
        expiry_id=exp["id"],
        future=exp["future"],
        future_con_id=exp["underlying_con_id"],
        future_expiry=exp["future_expiry"],
        trading_class=exp["trading_class"],
        expiry=exp["expiry"],
        multiplier=exp["multiplier"],
        future_multiplier=exp.get("future_multiplier"),
        future_currency=exp.get("future_currency"),
        future_price_magnifier=exp.get("future_price_magnifier"),
    )


def _baseline_info(baseline, settings):
    """Volume baseline description: matched snapshots (oldest first) and dates without a match."""
    current, matched = baseline["current"], baseline["snapshots"]
    return dict(
        lookback=settings.volume_lookback,
        min_periods=settings.volume_min_periods,
        min_baseline_volume=settings.min_baseline_volume,
        mode="session_time",
        time_tolerance_minutes=settings.volume_time_tolerance_minutes,
        session_close_et=settings.session_close,
        current_seconds_to_close=snapshots.seconds_to_close(
            current, settings.session_close
        )
        if current
        else None,
        snapshots=len(matched),
        trading_dates=[s["trading_date"] for s in reversed(matched)],
        captured_at=[s["captured_at"] for s in reversed(matched)],
        unmatched_trading_dates=list(reversed(baseline["skipped"])),
    )
