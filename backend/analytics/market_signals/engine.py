"""Evaluate eligible series into signal records, detect changes and disagreements, rank.

Incremental runs rewrite the affected suffix of statistical history and refresh
retained detail for series whose observations or explicit dependencies changed.
Full runs use the same evaluation functions to rebuild the derived tables.
"""

from bisect import bisect_left
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import pickle
from tempfile import TemporaryFile

from backend.markets.energy.countries import by_iso2
from backend.markets.energy.models import digest
from backend.markets.energy.quality import check_series, comparability
from backend.common.common import atomic_write_json

from . import classify
from .config import ENGINE_VERSION
from .inputs import (
    Catalog,
    Consensus,
    SeriesInput,
    classify_chain,
    meta_from_definition,
    pricing_series,
)
from .stats import SeriesStats, z_score_to_rarity

# Human-readable formulas stored with every detail record.
FORMULAS = {
    "change": "value(t) − value(previous comparable observation)",
    "pct_change": "100 × change / |previous value| (omitted when the profile marks percentages as meaningless or previous = 0)",
    "wow": "value(t) − value(t − 7 days) (weekly: previous week; daily: last observation within the lookup tolerance)",
    "mom": "value(t) − value(t − 1 month) (weekly: t − 28 days)",
    "yoy": "value(t) − value(same period last year) (weekly: t − 52 weeks)",
    "seasonal_level": "value(t) − mean(value at the same seasonal period in each of the prior 5 years); all 5 required (weekly: same weekday nearest the calendar anniversary)",
    "seasonal_change": "change(t) − mean(change at the same period in each of the prior 5 years); "
    "z = (change(t) − mean(sample)) / sd(sample), sample = same-season changes (±2 weeks around calendar anniversaries × 5 years, "
    "or the same month × 10 years)",
    "percentile": "100 × (#{prior x < value} + ½ #{prior x = value}) / n over the trailing window",
    "level_z": "(value − mean(prior window)) / sd(prior window)",
    "robust_change_z": "(change − median(prior changes)) / (IQR(prior changes) / 1.349)",
    "change_score": "(2Φ(|z|) − 1) × 100 of the primary anomaly z",
    "rarity_score": "2 × |percentile − 50|",
    "statistical_score": "max(change_score, rarity_weight × rarity_score)",
    "significance": "statistical_score × relevance × freshness × (0.5 + 0.5 × reliability)",
    "impact": "100 × relevance × scale; scale = min(1, |baseline deviation in kb/d| / full_scale_kbd) for physical "
    "flows/stocks, otherwise a labelled statistical proxy",
    "modeled_baseline": "seasonal-naive: previous value + 5-year average change for this period",
    "consensus_deviation": "actual (in event units) − recorded consensus",
    "contribution": "change(t) / world change(t) using the same-definition EIA International world total",
}

NOT_APPLICABLE = dict(
    available=False, reason="not applicable for this frequency/profile"
)


def _f(x):
    return None if x is None else float(x)


@dataclass
class SeriesResult:
    changes: list
    state: dict
    records: list
    history: list
    from_period: str | None
    revision_scores: list


class Engine:
    def __init__(self, root, config, store, *, now=None):
        self.root = Path(root)
        self.cfg = config
        self.store = store
        self.now = now or datetime.now(timezone.utc)
        self.now_iso = self.now.isoformat(timespec="seconds")

    # ================================================================== run
    def run(self, mode="incremental", *, refresh_weekly=False):
        last = self.store.last_ok_run()
        reason = None
        if mode == "incremental" and last is None:
            mode, reason = "full", "no previous successful run"
        elif mode == "incremental" and (
            last["config_digest"] != self.cfg.digest
            or last["engine_version"] != ENGINE_VERSION
        ):
            mode, reason = "full", "engine version or configuration changed"
        if refresh_weekly and mode != "incremental":
            raise ValueError(
                "Weekly refresh requires a compatible successful incremental baseline"
            )
        previous = last["catalog_watermark"] if mode == "incremental" else 0
        previous_inputs = (
            json.loads(last["detail"] or "{}").get("dependency_inputs", {})
            if mode == "incremental"
            else {}
        )
        run = self.store.begin_run(
            mode, ENGINE_VERSION, self.cfg.digest, previous, self.now_iso
        )
        try:
            # Stage one series at a time so full rebuilds retain the existing
            # atomic publication without holding all histories in memory.
            with TemporaryFile(dir=self.store.storage.settings.temp_dir) as pending:
                summary, inputs = self._prepare(
                    pending,
                    run,
                    mode,
                    previous,
                    previous_inputs,
                    refresh_weekly=refresh_weekly,
                )
                pending.seek(0)
                heavy_write = mode == "full" or summary["series_evaluated"] >= 20
                with self.store.db.transaction(heavy=heavy_write):
                    if mode == "full":
                        self.store.reset_derived()
                    remaining = summary["series_evaluated"]
                    while remaining > 0:
                        chunk_size = min(200, remaining)
                        chunk = [pickle.load(pending) for _ in range(chunk_size)]
                        remaining -= chunk_size
                        changes = [c for batch in chunk for c in batch.changes]
                        inserted = self.store.add_changes(changes)
                        revision_scores = [
                            s for batch in chunk for s in batch.revision_scores
                        ]
                        self.store.update_revision_scores(revision_scores)
                        inserted -= sum(
                            c["kind"] == "initial_load"
                            for batch in chunk
                            if batch.state["origin"] == "pricing"
                            for c in batch.changes
                        )
                        summary["changes_detected"] += inserted
                        self.store.write_series_batch(chunk)
                    pricing_points, disagreements, groups = pickle.load(pending)
                    for key, points in pricing_points:
                        self.store.save_external_points(key, points, self.now_iso)
                    self.store.deactivate(summary["deactivated"])
                    self.store.replace_disagreements(run, disagreements, groups)
                    summary.update(
                        disagreements_flagged=self.store.flagged_disagreements(),
                        mode=mode,
                        full_reason=reason,
                        run_id=run,
                        refreshed_weekly=refresh_weekly,
                    )
                    self.store.finish_run(
                        run,
                        "ok",
                        detail=dict(summary, dependency_inputs=inputs),
                        **{
                            k: summary[k]
                            for k in (
                                "catalog_watermark",
                                "pricing_digest",
                                "series_evaluated",
                                "records_written",
                                "changes_detected",
                                "disagreements_flagged",
                            )
                        },
                    )
            return summary
        except Exception as error:
            self.store.finish_run(
                run, "error", detail=f"{type(error).__name__}: {error}"
            )
            raise

    def _prepare(
        self, pending, run, mode, previous, previous_inputs, *, refresh_weekly
    ):
        cfg, store = self.cfg, self.store
        known = store.active_series() if mode == "incremental" else {}
        pricing, pricing_digest, pricing_problems = pricing_series(self.root)
        pricing_eligible = {}
        for item in pricing:
            assignment = cfg.assign(item.meta)
            if assignment:
                pricing_eligible[item.key] = (item, assignment)
        records = 0
        affected = set()
        # Stage catalog reads in chunks and release the heavy fundamentals snapshot
        # before pure-Python series evaluation or research database lookups.
        with TemporaryFile(dir=self.store.storage.settings.temp_dir) as staged:
            staged_count = 0
            with ExitStack() as stack:
                catalog = Catalog(self.root)
                stack.callback(catalog.close)
                consensus = Consensus(self.root, self.cfg, catalog=catalog)
                stack.callback(consensus.close)
                watermark = catalog.watermark
                eligible = {}
                for row in catalog.series():
                    assignment = cfg.assign(dict(row))
                    if assignment:
                        meta = meta_from_definition(row, json.loads(row["definition"]))
                        eligible["catalog:" + row["id"]] = (dict(row), assignment, meta)
                world = self._world_totals(catalog)
                world_inputs = {
                    product: digest(total) for product, total in world.items()
                }
                consensus_inputs = consensus.fingerprints()
                touched = (
                    catalog.touched_series(previous) if mode == "incremental" else set()
                )
                previous_world = previous_inputs.get("world", {})
                previous_consensus = previous_inputs.get("consensus", {})
                changed_world = {
                    product
                    for product in world_inputs.keys() | previous_world.keys()
                    if world_inputs.get(product) != previous_world.get(product)
                }
                changed_consensus = {
                    dataset
                    for dataset in consensus_inputs.keys() | previous_consensus.keys()
                    if consensus_inputs.get(dataset) != previous_consensus.get(dataset)
                }
                comparison_changes = set()
                # Refresh detail once for pre-fingerprint runs while preserving compact catalog history.
                seed_dependencies = mode == "incremental" and not previous_inputs
                to_evaluate = []
                for key, (row, assignment, meta) in eligible.items():
                    fresh = mode == "full" or key not in known
                    refresh = refresh_weekly and row["frequency"] == "weekly"
                    world_changed = (
                        assignment.profile.contribution
                        and row["country"]
                        and row["frequency"] == "monthly"
                        and row["product"] in changed_world
                    )
                    consensus_changed = (
                        row["source"] == "EIA" and row["dataset"] in changed_consensus
                    )
                    own_change = row["id"] in touched
                    if fresh or own_change:
                        comparison_changes.add(key)
                    metadata_changed = self._public_meta(meta) != known.get(key)
                    if not (
                        fresh
                        or refresh
                        or own_change
                        or world_changed
                        or consensus_changed
                        or metadata_changed
                        or seed_dependencies
                    ):
                        continue
                    to_evaluate.append((key, row, assignment, meta, fresh, refresh))

                for offset in range(0, len(to_evaluate), 200):
                    chunk = to_evaluate[offset : offset + 200]
                    sids = [row["id"] for _, row, _, _, _, _ in chunk]
                    pts_map = catalog.points_many(sids)
                    chains_map = catalog.chains_many(sids)
                    qual_map = catalog.quality_inputs_many(sids)
                    for key, row, assignment, meta, fresh, refresh in chunk:
                        sid = row["id"]
                        pickle.dump(
                            (
                                key,
                                assignment,
                                meta,
                                fresh,
                                refresh,
                                pts_map[sid],
                                chains_map[sid],
                                qual_map[sid],
                            ),
                            staged,
                        )
                        staged_count += 1

                disagreement_affected = (
                    None if mode == "full" or seed_dependencies else comparison_changes
                )
                disagreement_sids = self._disagreement_series_ids(
                    eligible, disagreement_affected, set()
                )
                disagreement_points = catalog.points_many(disagreement_sids)

            removed_catalog = {
                key
                for key in known.keys() - eligible.keys()
                if key.startswith("catalog:")
            }
            removed_groups = store.disagreement_groups(removed_catalog)
            if removed_groups:
                extra_sids = self._disagreement_series_ids(
                    eligible, disagreement_affected, removed_groups
                ) - set(disagreement_points)
                if extra_sids:
                    catalog = Catalog(self.root)
                    try:
                        disagreement_points.update(catalog.points_many(extra_sids))
                    finally:
                        catalog.close()

            staged.seek(0)
            for _ in range(staged_count):
                (
                    key,
                    assignment,
                    meta,
                    fresh,
                    refresh,
                    points,
                    raw_chain,
                    warning_counts,
                ) = pickle.load(staged)
                series = SeriesInput(key=key, meta=meta, points=points)
                chain = classify_chain(raw_chain)
                after = 0 if fresh else previous
                new = [
                    (k, r, p)
                    for k, r, p in chain
                    if r["id"] > after
                    and k not in ("initial_load", "metadata_revision")
                ]
                start = (
                    cfg.raw["history_start"]
                    if fresh or refresh
                    else min(
                        (r["period"] for k, r, p in chain if r["id"] > after),
                        default=None,
                    )
                )
                batch = self._evaluate(
                    run,
                    series,
                    assignment,
                    chain=chain,
                    new_changes=new,
                    start=start,
                    consensus=consensus,
                    world=world,
                    quality=self._quality(
                        None,
                        meta,
                        series.points,
                        chain,
                        warning_counts=warning_counts,
                    ),
                    rescore_from=cfg.raw["history_start"]
                    if seed_dependencies and not fresh
                    else start,
                )
                pickle.dump(batch, pending)
                records += len(batch.records)
                affected.add(key)

            disagreements, groups, related = self._disagreements(
                disagreement_points,
                eligible,
                disagreement_affected,
                removed_groups,
            )

        pricing_points = []
        known_points = store.external_points(pricing_eligible)
        pricing_inputs = {}
        previous_pricing = previous_inputs.get("pricing", {})
        for key, (item, assignment) in sorted(pricing_eligible.items()):
            fresh = mode == "full" or key not in known
            change_rows, changed_points = self._pricing_changes(
                run, item, fresh, known_points[key]
            )
            if changed_points:
                pricing_points.append((key, changed_points))
            dates = {
                p.period: p.value is not None and math.isfinite(p.value)
                for p in item.points
            }
            inputs = pricing_inputs[key] = dict(
                meta=digest(item.meta),
                core=digest([assignment.profile.name, item.meta["unit"]]),
                dates=digest(dates),
                prior_dates=digest(
                    {
                        p: valid
                        for p, valid in dates.items()
                        if p < cfg.raw["history_start"]
                    }
                ),
                breaks=sorted(item.breaks),
            )
            prior = previous_pricing.get(key)
            if not (fresh or change_rows or inputs != prior):
                continue
            start = self._pricing_start(key, dates, inputs, prior, change_rows, fresh)
            batch = self._evaluate(
                run,
                item,
                assignment,
                chain=None,
                new_changes=[],
                start=start,
                consensus=None,
                world=world,
                quality=None,
                pricing_changes=change_rows,
            )
            pickle.dump(batch, pending)
            records += len(batch.records)
            affected.add(key)
        pickle.dump((pricing_points, disagreements, groups), pending)
        return dict(
            series_eligible=len(eligible) + len(pricing_eligible),
            series_evaluated=len(affected),
            records_written=records,
            changes_detected=0,
            deactivated=sorted(
                known.keys() - eligible.keys() - pricing_eligible.keys()
            ),
            related_not_compared=related[:100],
            pricing_digest=pricing_digest,
            pricing_problems=pricing_problems,
            catalog_watermark=watermark,
            previous_watermark=previous,
        ), dict(world=world_inputs, consensus=consensus_inputs, pricing=pricing_inputs)

    def _pricing_start(self, key, dates, inputs, prior, changes, fresh):
        history_start = self.cfg.raw["history_start"]
        if (
            fresh
            or prior is None
            or any(
                inputs[field] != prior.get(field) for field in ("core", "prior_dates")
            )
        ):
            return history_start
        periods = {c["period"] for c in changes}
        periods.update(set(inputs["breaks"]) ^ set(prior["breaks"]))
        if inputs["dates"] != prior["dates"]:
            # The first-seen ledger retains withdrawn values. Compare publication
            # coverage to the derived history to catch deletions and restorations.
            numeric = {p for p, valid in dates.items() if valid and p >= history_start}
            periods.update(numeric ^ self.store.history_periods(key))
        return min(periods, default=None)

    # ============================================================ helpers
    def _world_totals(self, catalog):
        totals = {}
        for row in catalog.db.execute("""SELECT id, product FROM series WHERE source='EIA International' AND region='World'
                AND country IS NULL AND frequency='monthly' AND metric='production' ORDER BY id"""):
            totals[row["product"]] = dict(
                series_id=row["id"],
                values={
                    p.period: p.value
                    for p in catalog.points(row["id"])
                    if p.value is not None and math.isfinite(p.value)
                },
            )
        return totals

    def _quality(self, catalog, meta, points, chain, *, warning_counts=None):
        revisions = [
            (r["period"], r["value"], p["value"])
            for k, r, p in chain
            if k == "revision" and p is not None
        ]
        latest = {}
        for k, r, p in chain:
            if k == "revision":
                latest[r["period"]] = True
        if warning_counts is None:
            warning_counts = catalog.quality_inputs(meta["catalog_id"])
        meta = dict(meta, warning_counts=warning_counts)
        record = check_series(
            meta,
            [dict(date=p.period, value=p.value) for p in points],
            revisions=revisions,
            today=self.now.date().isoformat(),
        )
        recent = sorted({p.period for p in points})[-24:]
        record["revised_share"] = (
            sum(1 for period in recent if period in latest) / len(recent)
            if recent
            else 0
        )
        return record

    def _pricing_changes(self, run, item, initial, known):
        """First-seen evidence for prepared pricing values (they carry no revision chain)."""
        rows = []
        latest_points = {p.period: p for p in item.points}
        changed_points = [
            p
            for period, p in latest_points.items()
            if period not in known or known[period] != p.value
        ]
        frontier = max(known) if known else None
        for p in item.points:
            old = known.get(p.period)
            base = dict(
                run_id=run,
                origin="pricing",
                series_key=item.key,
                period=p.period,
                value=p.value,
                revision_abs=None,
                revision_pct=None,
                revision_sigma=None,
                material=0,
                revision_id=None,
                superseded_revision_id=None,
                catalog_run_id=None,
                detected_at=self.now_iso,
            )
            if p.period not in known:
                if not known:
                    continue  # first sight of the whole series: a baseline, not a release
                kind = "new_period" if p.period > frontier else "backfill"
                rows.append(dict(base, kind=kind, previous_value=None))
            elif old != p.value:
                change = None if old is None or p.value is None else p.value - old
                rows.append(
                    dict(
                        base,
                        kind="revision",
                        previous_value=old,
                        revision_abs=change,
                        revision_pct=change / abs(old) * 100
                        if change is not None and old
                        else None,
                    )
                )
        if not known:
            rows.append(
                dict(
                    run_id=run,
                    origin="pricing",
                    series_key=item.key,
                    period=max((p.period for p in item.points), default=""),
                    kind="initial_load",
                    value=None,
                    previous_value=None,
                    revision_abs=None,
                    revision_pct=None,
                    revision_sigma=None,
                    material=0,
                    revision_id=None,
                    superseded_revision_id=None,
                    catalog_run_id=None,
                    detected_at=self.now_iso,
                )
            )
        return [
            r for r in rows if r["kind"] != "initial_load" or initial
        ], changed_points

    # ========================================================== evaluate
    def _evaluate(
        self,
        run,
        series,
        assignment,
        *,
        chain,
        new_changes,
        start,
        consensus,
        world,
        quality,
        pricing_changes=(),
        rescore_from=None,
    ):
        cfg, meta, profile = self.cfg, series.meta, assignment.profile
        rule = cfg.raw["rules"][assignment.rule_index]
        window = cfg.window(meta["frequency"], series.irregular)
        points = series.points
        if meta["source"] in ("CFTC", "CFTC TFF"):
            from backend.common.cot import final

            points = [p for p in points if final(p.period[:10])]
        st = SeriesStats(
            points,
            meta["frequency"],
            window,
            irregular=series.irregular,
            cot=meta["source"] in ("CFTC", "CFTC TFF", "ICE"),
            percentile_years=profile.percentile_years,
            breaks=series.breaks,
        )
        if chain is not None:
            changes = defaultdict(list)
            for kind, row, pred in chain:
                changes[row["period"]].append((kind, row, pred))
        else:
            changes = defaultdict(list)
            for c in [*self.store.changes_for(series.key), *pricing_changes]:
                changes[c["period"]].append((c["kind"], c, None))

        # Revision size relative to the series' typical change at that period.
        def revision_size(kind, row, pred):
            if (
                kind != "revision"
                or pred is None
                or None in (row["value"], pred["value"])
            ):
                return None, None, 0
            delta = row["value"] - pred["value"]
            i = st.index.get(row["period"])
            sd = st.change_distribution(i).get("std") if i is not None else None
            sigma = abs(delta) / sd if sd else None
            material = int(
                sigma is not None and sigma >= cfg.scoring["material_revision_sigma"]
            )
            return delta, sigma, material

        change_rows = []
        for kind, row, pred in new_changes:
            revision, sigma, material = revision_size(kind, row, pred)
            change_rows.append(
                dict(
                    run_id=run,
                    origin="catalog",
                    series_key=series.key,
                    period=row["period"],
                    kind=kind,
                    value=row["value"],
                    previous_value=pred["value"] if pred else None,
                    revision_abs=revision,
                    revision_pct=revision / abs(pred["value"]) * 100
                    if revision is not None and pred["value"]
                    else None,
                    revision_sigma=sigma,
                    material=material,
                    revision_id=row["id"],
                    superseded_revision_id=pred["id"] if pred else None,
                    catalog_run_id=row["run_id"],
                    detected_at=row["recorded_at"] or self.now_iso,
                )
            )
        revision_scores = []
        if rescore_from is not None and chain is not None:
            new_ids = {row["id"] for _, row, _ in new_changes}
            for kind, row, pred in chain:
                if (
                    kind == "revision"
                    and row["period"] >= rescore_from
                    and row["id"] not in new_ids
                ):
                    _, sigma, material = revision_size(kind, row, pred)
                    revision_scores.append(
                        dict(id=row["id"], sigma=sigma, material=material)
                    )
        n = len(st.points)
        history_start = cfg.raw["history_start"][:10]
        from_period = max(start[:10], history_start) if start is not None else None
        first = bisect_left(st.dates, from_period) if from_period is not None else n
        # Reliability uses series-wide quality and the recent revision share.
        # Refresh the retained detail window even when a late revision only
        # changes the suffix of statistical history.
        detail_from = max(
            n - cfg.raw["detail_periods"], bisect_left(st.dates, history_start)
        )
        history, records = [], []
        for i in range(min(first, detail_from), n):
            core = self._core(st, i, series, assignment)
            if i >= first:
                history.append(
                    (
                        series.key,
                        core["period"],
                        core["value"],
                        core["previous"].get("change"),
                        core["previous"].get("pct_change"),
                        core["yoy"].get("change"),
                        core["seasonal_level"].get("deviation"),
                        core["level_distribution"].get("percentile"),
                        core["statistical"]["anomaly_z"],
                        core["statistical"]["score"],
                        core["direction"]["direction"],
                    )
                )
            if i >= detail_from:
                record = self._record(
                    core,
                    st,
                    i,
                    series,
                    assignment,
                    rule,
                    changes,
                    consensus,
                    world,
                    quality,
                )
                records.append(
                    dict(
                        id=digest([series.key, record["period"]])[:24],
                        series_key=series.key,
                        period=record["period"],
                        run_id=run,
                        statistical_score=record["statistical"]["score"],
                        impact_score=record["impact"].get("score"),
                        significance=record["significance"],
                        direction=record["direction"]["direction"],
                        development_status=record["development"]["status"],
                        detected_at=record["development"].get("detected_at"),
                        market=assignment.market,
                        profile=profile.name,
                        record=record,
                        input_hash=record["input_hash"],
                    )
                )
        state = dict(
            series_key=series.key,
            origin=series.origin,
            source=meta["source"],
            title=meta["title"],
            profile=profile.name,
            relevance=assignment.relevance,
            market=assignment.market,
            last_period=st.dates[-1] if n else None,
            computed_run_id=run,
            meta=self._public_meta(meta),
        )
        # Series without numeric observations are recorded too, so later runs do not treat them as new.
        return SeriesResult(
            change_rows or pricing_changes,
            state,
            records,
            history,
            from_period,
            revision_scores,
        )

    @staticmethod
    def _public_meta(meta):
        keys = (
            "source",
            "source_series_id",
            "title",
            "metric",
            "product",
            "commodity",
            "country",
            "region",
            "frequency",
            "unit",
            "scope",
            "dataset",
            "catalog_id",
            "stale_after_days",
            "facility",
            "origin_country",
            "destination_country",
        )
        return {k: meta.get(k) for k in keys} | {"metadata": meta.get("metadata") or {}}

    @staticmethod
    def _compare(st, i, kind, basis, pct):
        result = st.comparison(i, st.at_offset(i, kind), basis, pct)
        if not result["available"]:
            result["reason"] = f"no {basis} comparison observation"
        return result

    def _core(self, st, i, series, assignment):
        """Statistics, score and direction for one observation (every period; stored in signal_history)."""
        meta, profile = series.meta, assignment.profile
        freq, pct = meta["frequency"], profile.pct_meaningful
        j, prev_reason = st.prev[i]
        previous = st.comparison(i, j, "previous comparable observation", pct)
        if not previous["available"]:
            previous["reason"] = prev_reason
        record = dict(
            period=st.dates[i],
            value=float(st.values[i]),
            unit=meta["unit"],
            frequency=freq,
            previous=previous,
            yoy=self._compare(
                st,
                i,
                "year",
                "52 weeks earlier" if freq == "weekly" else "same period last year",
                pct,
            ),
            seasonal_level=st.seasonal_level(i, pct_meaningful=pct)
            if profile.seasonal_level and freq in ("daily", "weekly", "monthly")
            else NOT_APPLICABLE,
            seasonal_change=st.seasonal_change(i)
            if profile.seasonal_change
            else NOT_APPLICABLE,
            level_distribution=st.level_distribution(i),
            change_distribution=st.change_distribution(i),
        )
        record["statistical"] = classify.statistical(record, profile)
        record["direction"] = classify.direction(
            record, profile, meta, assignment.market, self.cfg.scoring
        )
        return record

    def _record(
        self,
        record,
        st,
        i,
        series,
        assignment,
        rule,
        changes,
        consensus,
        world,
        quality,
    ):
        """Full evidence record for the newest detail_periods observations."""
        cfg, meta, profile = self.cfg, series.meta, assignment.profile
        freq, pct = meta["frequency"], profile.pct_meaningful
        period, previous, stat = (
            record["period"],
            record["previous"],
            record["statistical"],
        )
        j = st.prev[i][0]
        record["wow"] = (
            self._compare(st, i, "week", "week over week", pct)
            if freq in ("daily", "weekly")
            else NOT_APPLICABLE
        )
        record["mom"] = (
            self._compare(st, i, "month", "month over month", pct)
            if freq in ("daily", "weekly", "monthly")
            else NOT_APPLICABLE
        )
        record["baselines"] = baselines = self._baselines(
            record, meta, profile, consensus
        )
        primary = next(
            (
                b
                for kind in ("consensus", "modeled", "previous_period")
                for b in baselines
                if b["kind"] == kind and b["available"]
            ),
            None,
        )
        record["primary_baseline"] = primary
        if profile.contribution:
            record["contribution"] = self._contribution(meta, period, previous, world)
        fresh = classify.freshness(meta, period, self.now, cfg.scoring)
        revision_profile = dict(revised_share=(quality or {}).get("revised_share", 0))
        rel = classify.reliability(meta, quality, revision_profile, record, rule)
        record.update(
            freshness=fresh,
            reliability=rel,
            impact=classify.impact(
                record, profile, meta, assignment.relevance, stat, cfg.scoring
            ),
            relevance=dict(
                score=assignment.relevance,
                base=assignment.base_relevance,
                country_weight=assignment.country_weight,
                rule=assignment.rule_index,
                profile=profile.name,
                market=assignment.market,
            ),
        )
        record["significance"] = classify.significance(
            stat["score"], assignment.relevance, fresh, rel["score"]
        )
        record["tier"] = classify.tier(
            record["significance"], fresh["status"], cfg.scoring
        )
        record["confidence"] = classify.confidence(
            rel["score"], record, primary and primary["kind"], record["direction"]
        )
        record["development"] = self._development(series, period, changes, st, j)
        record["evidence"] = self._evidence(st, i, j, series, record)
        record["source_refs"] = self._source_refs(series, record)
        record["formulas"] = {
            k: FORMULAS[k] for k in FORMULAS if self._formula_used(k, record)
        }
        record["missing"] = [
            dict(
                field=name,
                reason=record[name].get("reason") or record[name].get("z_reason"),
            )
            for name in (
                "previous",
                "wow",
                "mom",
                "yoy",
                "seasonal_level",
                "seasonal_change",
                "level_distribution",
                "change_distribution",
            )
            if not record[name].get("available") and record[name] is not NOT_APPLICABLE
        ]
        record["series"] = dict(
            key=series.key,
            title=meta["title"],
            source=meta["source"],
            source_series_id=meta["source_series_id"],
            metric=meta["metric"],
            product=meta["product"],
            country=meta.get("country"),
            region=meta.get("region"),
            scope=meta.get("scope"),
            geography=(
                by_iso2()[meta["country"]]["display_name"]
                if meta.get("country") in by_iso2()
                else meta.get("region")
            ),
            dataset=meta.get("dataset"),
            catalog_id=meta.get("catalog_id"),
        )
        record["engine_version"] = ENGINE_VERSION
        # Request-time freshness and ranking use their own clock. Fingerprint
        # the evidence and computed fields that depend on the input vintage.
        record["input_hash"] = digest(
            [
                self.cfg.digest,
                fresh["limit_days"],
                {
                    key: value
                    for key, value in record.items()
                    if key not in ("freshness", "significance", "tier")
                },
            ]
        )
        return record

    def _baselines(self, record, meta, profile, consensus):
        value, previous = record["value"], record["previous"]
        out = []
        out.append(
            dict(
                kind="previous_period",
                label="Previous period (actual)",
                available=previous["available"],
                value=previous.get("reference_value"),
                period=previous.get("reference_period"),
                deviation=previous.get("change"),
                deviation_native=previous.get("change"),
                reason=previous.get("reason"),
            )
        )
        seasonal = record["seasonal_level"]
        if seasonal is not NOT_APPLICABLE:
            out.append(
                dict(
                    kind="seasonal",
                    label="5-year seasonal average level (actual history)",
                    available=seasonal.get("available", False),
                    value=seasonal.get("average"),
                    periods=seasonal.get("periods"),
                    deviation=seasonal.get("deviation"),
                    deviation_native=seasonal.get("deviation"),
                    reason=seasonal.get("reason"),
                    note="Level context; not used for impact (a level gap is not a period flow).",
                )
            )
        if profile.seasonal_change:
            norm = record["seasonal_change"].get("norm_change")
            ok = norm is not None and previous["available"]
            out.append(
                dict(
                    kind="modeled",
                    label="Modeled: seasonal-naive (previous + 5-year average change)",
                    method="seasonal_naive_v1",
                    available=ok,
                    value=previous["reference_value"] + norm if ok else None,
                    deviation=value - (previous["reference_value"] + norm)
                    if ok
                    else None,
                    deviation_native=value - (previous["reference_value"] + norm)
                    if ok
                    else None,
                    reason=None
                    if ok
                    else (
                        record["seasonal_change"].get("norm_reason")
                        or record["seasonal_change"].get("reason")
                        or previous.get("reason")
                    ),
                    note="A deterministic projection from this series alone, not a market expectation.",
                )
            )
        if consensus is not None and consensus.mapped(meta):
            c = consensus.lookup(meta, record["period"])
            label = "Analyst consensus (recorded in the events database)"
            if c["available"]:
                if c["basis"] == "change":
                    actual = (
                        previous["change"] * c["factor"]
                        if previous["available"]
                        else None
                    )
                else:
                    actual = value * c["factor"]
                if actual is None:
                    c = dict(
                        c,
                        available=False,
                        reason="actual change unavailable for comparison",
                    )
                else:
                    dev = actual - c["expected"]
                    c = dict(
                        c,
                        actual=actual,
                        deviation=dev,
                        deviation_native=dev / c["factor"],
                        value=c["expected"],
                    )
                    label = f"Analyst consensus ({c.get('source') or 'unnamed source'}, {c.get('quality')})"
            out.append(dict(c, label=label))
        return out

    def _contribution(self, meta, period, previous, world):
        total = world.get(meta.get("product"))
        if not meta.get("country"):
            return dict(available=False, reason="aggregate series")
        if meta["frequency"] != "monthly" or total is None:
            return dict(
                available=False,
                reason=f"no same-definition monthly world total for product {meta.get('product')!r}; "
                "other definitions are not substituted",
            )
        world_value = total["values"].get(period)
        prior = (
            total["values"].get(previous.get("reference_period"))
            if previous.get("available")
            else None
        )
        if world_value is None:
            return dict(
                available=False, reason=f"world total not yet available for {period}"
            )
        result = dict(
            available=True,
            world_series_id=total["series_id"],
            world_value=world_value,
            share_pct=100
            * (previous["reference_value"] + previous["change"])
            / world_value
            if previous.get("available") and world_value != 0
            else None,
        )
        if prior is not None and previous.get("available"):
            world_change = world_value - prior
            result.update(
                world_change=world_change,
                change_pct_of_world=100 * previous["change"] / world_value
                if world_value != 0
                else None,
                share_of_world_change=previous["change"] / world_change
                if world_change
                else None,
            )
        return result

    def _development(self, series, period, changes, st, j):
        entries = changes.get(period, [])
        kinds = [k for k, _, _ in entries]
        result = dict(change_kinds=kinds)
        new = next((row for k, row, _ in entries if k == "new_period"), None)
        if new is not None:
            result.update(
                status="new_release",
                detected_at=new["recorded_at"]
                if series.origin == "catalog"
                else new["detected_at"],
                revised_since_release="revision" in kinds[kinds.index("new_period") :],
            )
            # Prior period revised in the same release: the change compares two values of one vintage.
            if j is not None and series.origin == "catalog":
                prior = [
                    (row, pred)
                    for k, row, pred in changes.get(st.dates[j], [])
                    if k == "revision" and row["run_id"] == new["run_id"]
                ]
                if prior:
                    row, pred = prior[-1]
                    result["previous_revised_in_same_release"] = dict(
                        first_seen_value=pred["value"], revised_value=row["value"]
                    )
        elif "revision" in kinds:
            result.update(
                status="revised",
                detected_at=next(
                    (
                        row["recorded_at"]
                        if series.origin == "catalog"
                        else row["detected_at"]
                    )
                    for k, row, _ in reversed(entries)
                    if k == "revision"
                ),
            )
        elif "restoration" in kinds:
            result["status"] = "restored"
        elif "backfill" in kinds:
            result["status"] = "historical_backfill"
        else:
            result["status"] = "baseline_import"
            result["note"] = (
                "Present since the first capture of this series; publication time unknown."
            )
        result["fresh_development"] = result["status"] == "new_release"
        return result

    def _evidence(self, st, i, j, series, record):
        def ref(label, k):
            p = st.points[k]
            return dict(
                label=label,
                period=p.period,
                value=p.value,
                revision_id=p.revision_id,
                recorded_at=p.recorded_at,
                raw_sha256=p.raw_sha256,
            )

        items = [ref("observation", i)]
        if j is not None:
            items.append(ref("previous comparable observation", j))
        for name in ("wow", "mom", "yoy"):
            if record[name].get("available") and record[name]["reference_period"] != (
                st.dates[j] if j is not None else None
            ):
                items.append(
                    ref(
                        record[name]["basis"],
                        st.index[record[name]["reference_period"]],
                    )
                )
        if record["seasonal_level"].get("available"):
            items += [
                ref("seasonal comparison period", st.index[p])
                for p in record["seasonal_level"]["periods"]
            ]
        return items

    def _source_refs(self, series, record):
        meta = series.meta
        refs = dict(
            series_key=series.key,
            source=meta["source"],
            source_series_id=meta["source_series_id"],
            dataset=meta.get("dataset"),
            source_url=(meta.get("metadata") or {}).get("source_url"),
            revision_ids=sorted(
                {e["revision_id"] for e in record["evidence"] if e.get("revision_id")}
            ),
            raw_sha256=sorted(
                {e["raw_sha256"] for e in record["evidence"] if e.get("raw_sha256")}
            ),
        )
        if series.origin == "catalog":
            refs.update(
                catalog="data/db/fundamentals.duckdb",
                catalog_series_id=meta["catalog_id"],
            )
        else:
            refs.update(
                pricing_file="data/derived/pricing/" + meta["metadata"]["file"],
                pricing_sha256=meta["metadata"].get("sha256"),
                formula=meta["metadata"].get("formula"),
                legs=meta["metadata"].get("legs"),
            )
        consensus = next(
            (
                b
                for b in record["baselines"]
                if b["kind"] == "consensus" and b.get("available")
            ),
            None,
        )
        if consensus:
            refs["consensus"] = dict(
                events_db="data/db/fundamentals.duckdb",
                event_id=consensus["event_id"],
                metric=consensus["event_metric"],
                entered_at=consensus.get("entered_at"),
            )
        return refs

    @staticmethod
    def _formula_used(name, record):
        stat = record["statistical"]
        return {
            "change": record["previous"].get("available"),
            "pct_change": record["previous"].get("pct_change") is not None,
            "wow": record["wow"].get("available"),
            "mom": record["mom"].get("available"),
            "yoy": record["yoy"].get("available"),
            "seasonal_level": record["seasonal_level"].get("available"),
            "seasonal_change": record["seasonal_change"].get("available"),
            "percentile": record["level_distribution"].get("available"),
            "level_z": record["level_distribution"].get("z") is not None,
            "robust_change_z": stat["anomaly_method"] == "robust_change_z",
            "change_score": stat["change_score"] is not None,
            "rarity_score": stat["rarity_score"] is not None,
            "statistical_score": stat["score"] is not None,
            "significance": record["significance"] is not None,
            "impact": record["impact"].get("score") is not None,
            "modeled_baseline": any(
                b["kind"] == "modeled" and b["available"] for b in record["baselines"]
            ),
            "consensus_deviation": any(
                b["kind"] == "consensus" and b["available"] for b in record["baselines"]
            ),
            "contribution": (record.get("contribution") or {}).get("available", False),
        }[name]

    # ======================================================== disagreements
    def _disagreement_series_ids(self, eligible, affected, removed_groups):
        cfg = self.cfg
        groups = defaultdict(list)
        for key, (row, _, _) in eligible.items():
            meta = dict(row)
            del meta["definition"]
            group = (
                meta["country"],
                meta["region"],
                meta["metric"],
                meta["product"],
                meta["frequency"],
                meta["unit"],
                cfg.scope_class(meta["scope"]),
                meta["origin_country"],
                meta["destination_country"],
                meta["facility"],
            )
            groups[group].append((key, meta))
        needed = set()
        for group, members in groups.items():
            if len({m["source"] for _, m in members}) < 2:
                continue
            group_key = digest([str(x) for x in group])[:16]
            if (
                affected is not None
                and group_key not in removed_groups
                and not any(k in affected for k, _ in members)
            ):
                continue
            for a in range(len(members)):
                for b in range(a + 1, len(members)):
                    (_, ma), (_, mb) = members[a], members[b]
                    if ma["source"] == mb["source"]:
                        continue
                    left = dict(ma, scope=cfg.scope_class(ma["scope"]))
                    right = dict(mb, scope=cfg.scope_class(mb["scope"]))
                    if comparability(left, right)["status"] != "not_comparable":
                        needed.add(ma["id"])
                        needed.add(mb["id"])
        return needed

    def _disagreements(self, points_source, eligible, affected, removed_groups):
        """Same-definition series from different sources, compared only at identical reference periods."""
        cfg = self.cfg
        groups, related = defaultdict(list), defaultdict(list)
        for key, (row, _, _) in eligible.items():
            meta = dict(row)
            del meta["definition"]
            group = (
                meta["country"],
                meta["region"],
                meta["metric"],
                meta["product"],
                meta["frequency"],
                meta["unit"],
                cfg.scope_class(meta["scope"]),
                meta["origin_country"],
                meta["destination_country"],
                meta["facility"],
            )
            groups[group].append((key, meta))
            if meta["country"]:
                related[(meta["country"], meta["metric"], meta["frequency"])].append(
                    (key, meta)
                )
        records, touched_groups = [], set(removed_groups)
        cache = {}

        def points(key, meta):
            if key not in cache:
                raw = (
                    points_source.get(meta["id"], ())
                    if isinstance(points_source, dict)
                    else points_source.points(meta["id"])
                )
                cache[key] = {p.period: p.value for p in raw if p.value is not None}
            return cache[key]

        for group, members in sorted(groups.items(), key=lambda g: str(g[0])):
            if len({m["source"] for _, m in members}) < 2:
                continue
            group_key = digest([str(x) for x in group])[:16]
            if (
                affected is not None
                and group_key not in removed_groups
                and not any(k in affected for k, _ in members)
            ):
                continue
            touched_groups.add(group_key)
            for a in range(len(members)):
                for b in range(a + 1, len(members)):
                    (ka, ma), (kb, mb) = members[a], members[b]
                    if ma["source"] == mb["source"]:
                        continue
                    left = dict(ma, scope=cfg.scope_class(ma["scope"]))
                    right = dict(mb, scope=cfg.scope_class(mb["scope"]))
                    check = comparability(left, right)
                    if check["status"] == "not_comparable":
                        continue
                    record = self._compare_pair(
                        group,
                        group_key,
                        (ka, ma, points(ka, ma)),
                        (kb, mb, points(kb, mb)),
                        check,
                    )
                    if record:
                        records.append(record)
        # Related series that must not be compared (different products, units or scopes) — reported, never scored.
        skipped = []
        for (country, metric, frequency), members in sorted(related.items()):
            if len({m["source"] for _, m in members}) < 2:
                continue
            for a in range(len(members)):
                for b in range(a + 1, len(members)):
                    ma, mb = members[a][1], members[b][1]
                    if ma["source"] == mb["source"]:
                        continue
                    check = comparability(
                        dict(ma, scope=cfg.scope_class(ma["scope"])),
                        dict(mb, scope=cfg.scope_class(mb["scope"])),
                    )
                    if check["status"] == "not_comparable":
                        skipped.append(
                            dict(
                                country=country,
                                metric=metric,
                                frequency=frequency,
                                series=[
                                    f"{ma['source']}:{ma['source_series_id']}",
                                    f"{mb['source']}:{mb['source_series_id']}",
                                ],
                                reasons=check["reasons"],
                            )
                        )
        return records, None if affected is None else sorted(touched_groups), skipped

    def _compare_pair(self, group, group_key, a, b, check):
        cfg = self.cfg.scoring
        (ka, ma, pa), (kb, mb, pb) = a, b
        common = sorted(set(pa) & set(pb))
        if not common:
            return None
        period = common[-1]
        va, vb = pa[period], pb[period]
        scale = (abs(va) + abs(vb)) / 2
        rel = (va - vb) / scale if scale else 0.0
        history = []
        for p in common[-37:-1]:
            s = (abs(pa[p]) + abs(pb[p])) / 2
            if s:
                history.append((pa[p] - pb[p]) / s)
        gap_z = None
        if len(history) >= cfg["disagreement_min_history"]:
            mean = sum(history) / len(history)
            sd = (sum((h - mean) ** 2 for h in history) / (len(history) - 1)) ** 0.5
            gap_z = (rel - mean) / sd if sd > 0 else None
        kinds, scores = [], []
        if abs(rel) >= cfg["disagreement_min_relative_gap"]:
            if gap_z is not None and abs(gap_z) >= 2:
                kinds.append("level_gap")
                scores.append(z_score_to_rarity(gap_z))
            elif (
                gap_z is None
                and len(history) < cfg["disagreement_min_history"]
                and abs(rel) >= 3 * cfg["disagreement_min_relative_gap"]
            ):
                kinds.append("level_gap_unassessed")
                scores.append(50.0)
        from backend.markets.energy.time import shift

        prior = shift(period, ma["frequency"], -1)
        conflict = None
        if prior in pa and prior in pb:
            ca, cb = pa[period] - pa[prior], pb[period] - pb[prior]
            typical = []
            for series in (pa, pb):
                moves = [
                    abs(series[p] - series[shift(p, ma["frequency"], -1)])
                    for p in common[-37:-1]
                    if shift(p, ma["frequency"], -1) in series
                ]
                typical.append(sorted(moves)[len(moves) // 2] if moves else None)
            conflict = dict(
                change_a=ca,
                change_b=cb,
                typical_abs_change_a=typical[0],
                typical_abs_change_b=typical[1],
            )
            if (
                ca * cb < 0
                and all(t is not None for t in typical)
                and abs(ca) >= typical[0]
                and abs(cb) >= typical[1]
            ):
                kinds.append("direction_conflict")
                scores.append(75.0)
        latest = dict(a=max(pa), b=max(pb))
        return dict(
            id=digest([group_key, ka, kb])[:24],
            group_key=group_key,
            period=period,
            flagged=bool(kinds),
            kinds=kinds,
            score=max(scores) if scores else 0.0,
            group=dict(
                zip(
                    (
                        "country",
                        "region",
                        "metric",
                        "product",
                        "frequency",
                        "unit",
                        "scope_class",
                        "origin_country",
                        "destination_country",
                        "facility",
                    ),
                    group,
                )
            ),
            members=[
                dict(
                    series_key=ka,
                    source=ma["source"],
                    source_series_id=ma["source_series_id"],
                    scope=ma["scope"],
                    value=va,
                    latest_period=latest["a"],
                ),
                dict(
                    series_key=kb,
                    source=mb["source"],
                    source_series_id=mb["source_series_id"],
                    scope=mb["scope"],
                    value=vb,
                    latest_period=latest["b"],
                ),
            ],
            compared_period_note=None
            if latest["a"] == latest["b"] == period
            else f"Latest periods differ ({latest['a']} vs {latest['b']}); compared only at the latest common period {period}.",
            absolute_gap=va - vb,
            relative_gap=rel,
            gap_history=dict(
                n=len(history), mean=sum(history) / len(history) if history else None
            ),
            gap_z=gap_z,
            direction=conflict,
            comparability=check,
            caveat="Same declared definition after scope normalization; source methodologies can still differ. "
            "A gap is judged against the pair's own historical gap, so a stable definitional offset is not flagged.",
        )


# ============================================================== ranking
def rank(
    records, now, scoring, *, include_stale=False, include_revised=False, min_tier=None
):
    """Rank latest records at `now`: freshness, significance and tier recomputed for the query time."""
    order = {"high": 0, "medium": 1, "low": 2, "noise": 3, "insufficient_data": 4}
    out = []
    for record in records:
        meta = dict(
            frequency=record["frequency"],
            stale_after_days=record["freshness"].get("limit_days"),
        )
        fresh = classify.freshness(meta, record["period"], now, scoring)
        sig = classify.significance(
            record["statistical"]["score"],
            record["relevance"]["score"],
            fresh,
            record["reliability"]["score"],
        )
        tier = classify.tier(sig, fresh["status"], scoring)
        if not include_stale and fresh["status"] != "fresh":
            continue
        if not include_revised and record["development"]["status"] in (
            "revised",
            "historical_backfill",
            "restored",
        ):
            continue
        if min_tier and order[tier] > order[min_tier]:
            continue
        out.append(dict(record, freshness=fresh, significance=sig, tier=tier))
    out.sort(
        key=lambda r: (
            order[r["tier"]],
            -(r["significance"] or 0),
            -(r["impact"].get("score") or 0),
            r["series"]["key"],
        )
    )
    for position, record in enumerate(out, 1):
        record["rank"] = position
        record["headline"] = headline(record)
    return out


def _fmt(value, unit):
    if value is None:
        return "n/a"
    return f"{classify.fmt_number(value)} {unit}"


def _ordinal(n):
    suffix = (
        "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    )
    return f"{n}{suffix}"


def headline(record):
    """Deterministic one-line summary (dashboard cards, Telegram)."""
    s, unit = record["series"], record["unit"]
    where = s.get("geography")
    redundant = (
        not where
        or where == "Global"
        or where.lower() in s["title"].lower()
        or (s.get("country") == "US" and s["title"].startswith("U.S."))
    )
    title = s["title"] if redundant else f"{where}: {s['title']}"
    parts = [
        f"{title} ({s['source']}, {record['period']}): {_fmt(record['value'], unit)}"
    ]
    prev = record["previous"]
    if prev.get("available"):
        change = prev["change"]
        pct = (
            f", {prev['pct_change']:+.1f}%"
            if prev.get("pct_change") is not None
            else ""
        )
        parts.append(
            f"{'+' if change >= 0 else ''}{_fmt(change, unit)}{pct} vs {prev['reference_period']}"
        )
    base = record.get("primary_baseline")
    if (
        base
        and base["kind"] in ("consensus", "modeled")
        and base.get("deviation") is not None
    ):
        deviation = base["deviation"]
        parts.append(
            f"{'+' if deviation >= 0 else ''}{_fmt(deviation, base.get('units') or unit)} vs {base['kind']}"
        )
    seasonal = record["seasonal_level"]
    if seasonal.get("available") and seasonal.get("deviation_pct") is not None:
        parts.append(f"{seasonal['deviation_pct']:+.1f}% vs 5y seasonal avg")
    level = record["level_distribution"]
    if level.get("available"):
        parts.append(f"{_ordinal(round(level['percentile']))} percentile")
    d = record["direction"]
    parts.append(
        f"{d['direction']} ({d['market']})"
        if d["direction"] not in ("unknown",)
        else "direction: unknown"
    )
    return "; ".join(parts)


def write_reports(root, store, scoring, now, summary):
    rows = [
        json.loads(r["record"])
        for r in store.db.execute("SELECT record FROM signals WHERE is_latest=1")
    ]
    ranked = rank(rows, now, scoring)
    top = [
        dict(
            rank=r["rank"],
            tier=r["tier"],
            significance=r["significance"],
            statistical_score=r["statistical"]["score"],
            impact_score=r["impact"].get("score"),
            direction=r["direction"]["direction"],
            headline=r["headline"],
            series_key=r["series"]["key"],
            period=r["period"],
            development=r["development"]["status"],
        )
        for r in ranked[:50]
    ]
    atomic_write_json(
        dict(
            generated_at=now.isoformat(timespec="seconds"),
            engine_version=ENGINE_VERSION,
            ranked=top,
            summary=summary,
        ),
        Path(root) / "reports/market_signals_latest.json",
    )
    return top
