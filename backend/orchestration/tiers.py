"""Which existing job runs in which synchronization tier.

Every job is an existing script or registered source; this module only assigns
them to tiers. Implementations stay in their own packages:

  collectors      repository scripts (formerly sync_all.collection_steps)
  fast sources    paired monitoring collectors
  energy sources  paired collectors feeding energy/sync.py
  stages          offline preparation over already-committed files

sync_all.py runs the union of the three tiers in a single pass (one model
rebuild, one normalization, one assessment).
"""

from dataclasses import dataclass, field, replace
from backend.analytics.assessment.work_queue import (
    TIMEOUT_SECONDS as ASSESSMENT_TIMEOUT,
)
from backend.collectors.monitoring.registry import (
    sources_for_tier as monitoring_sources,
)
from backend.common.collector_config import (
    frozen_jobs,
    read_config,
    source_rows,
    collection_config,
    collectors,
)
from backend.markets.energy.registry import sources_for_tier as energy_sources_for_tier


@dataclass(frozen=True)
class Step:
    script: str
    timeout: int
    args: tuple[str, ...] = ()
    model_input: bool = True

    @property
    def key(self):
        # Same keys as the historical sync_all status file (e.g. "x.py --prepare-only").
        return " ".join((self.script, *self.args))


@dataclass(frozen=True)
class Tier:
    name: str
    description: str
    collection: tuple[Step, ...] = ()
    fast_sources: tuple[str, ...] = ()
    energy_sources: tuple[str, ...] = ()
    # Energy catalog sources normalized after collection. None normalizes every
    # dataset (full rebuild); EXCLUDE_SLOW normalizes everything but slow-tier sources.
    energy_scope: tuple[str, ...] | str | None = None
    stages: tuple[str, ...] = ()
    options: tuple[Step, ...] = ()
    model: bool = True
    # Merged tiers (sync_all) hold every tier lock.
    locks: tuple[str, ...] = field(default=())
    # Every registered source, including ones not yet assigned to a tier (sync_all).
    complete: bool = False
    # A subset of a tier selected with --only (orchestration/scheduler.py); see focus().
    focused: bool = False
    # A focused run in its own execution lane (LANES): its own lock, so a busy tier cannot delay it.
    lane: str | None = None

    @property
    def model_steps(self):
        return tuple(step for step in MODEL_STEPS if step.script not in self.stages)

    @property
    def run_name(self):
        """Lock, progress and 'running' name of this run: the tier, or '<tier>_<lane>' for a lane run."""
        return f"{self.name}_{self.lane}" if self.lane else self.name


EXCLUDE_SLOW = "exclude-slow"

VALIDATION_STEP = Step("pipeline/01_validate.py", 3600)
# pipeline/01_validate.py exit codes: 3 = only non-model datasets failed integrity
# checks (reported, not blocking); 2 = a model input failed. Staleness never blocks.
# Any other code (1 = uncaught exception, timeout, signal) means validation did not
# finish, so model inputs are unverified and the rebuild is blocked.
VALIDATION_NON_MODEL_FAILURE = 3
# 4 = a model input has not been collected yet (initial synchronization): the rebuild waits; validation and model
# steps are recorded as skipped (pending), not failed.
VALIDATION_INPUTS_PENDING = 4
MODEL_STEPS = (
    Step("pipeline/02_build_monthly_model_table.py", 3600),
    Step("pipeline/03_build_features.py", 3600),
    Step("pipeline/04_latest_snapshot.py", 3600),
    Step("asof/61_current_trading_snapshot.py", 3600),
)

ENERGY = "energy/sync.py"
CURRENT_SNAPSHOT = MODEL_STEPS[-1].script
PETROLEUM_PREPARE = "petroleum_trade/sync.py --prepare-only"
TRADE_MIRROR = "trade_mirror/build.py"
# Offline stages in dependency order; a tier runs the subset it lists.
STAGES = {
    "weather/gfs_sync.py": Step("weather/gfs_sync.py", 900),
    # Opt-in, bounded OHLCV collection; a stage selector avoids a model rebuild.
    "equities/scheduled.py": Step("equities/scheduled.py", 420),
    "options/volatility/scheduled.py": Step("options/volatility/scheduled.py", 360),
    # Scheduled captures may wait up to two minutes for the shared market-data lines.
    "equities/options_scheduled.py": Step("equities/options_scheduled.py", 300),
    # Event database: attaches committed EIA weekly data to scheduled releases.
    "events/sync.py": Step("events/sync.py", 300, ("--collections-only",)),
    "events/sync.py --reactions-only": Step(
        "events/sync.py", 1800, ("--reactions-only",), model_input=False
    ),
    # Bounded AIS research processing of already-streamed messages.
    "tanker_activity/sync.py": Step("tanker_activity/sync.py", 300),
    # Missing/outage sources are explicit inference inputs; reads committed evidence only.
    "fast/build_infrastructure_status.py": Step(
        "fast/build_infrastructure_status.py", 900
    ),
    # Normalized catalog; collects the tier's energy sources first (timeout computed per tier).
    ENERGY: Step(ENERGY, 0),
    CURRENT_SNAPSHOT: MODEL_STEPS[-1],
    # Offline customs publication. Allow a cold rebuild of full reporter history; completed reporters
    # are checkpointed so the next run only repeats changed or unfinished reporters.
    PETROLEUM_PREPARE: Step("petroleum_trade/sync.py", 7200, ("--prepare-only",)),
    # Rebuilding changed bilateral products on the archive volume can exceed ten minutes.
    TRADE_MIRROR: Step(TRADE_MIRROR, 1800),
    # Prepared customs evidence, PortWatch history and bounded Finnish AIS snapshots. Usually about a minute; after a
    # large trade preparation most customs slices are read again, which took 935 s on the production host.
    "russian_seaborne/sync.py": Step("russian_seaborne/sync.py", 1200),
    # Independent vintage evidence cannot overwrite current dashboard values.
    "macro_market/sync_publisher_vintages.py": Step(
        "macro_market/sync_publisher_vintages.py", 1800, model_input=False
    ),
    "market_context/prepare.py": Step("market_context/prepare.py", 300),
    # Republishes the options volatility JSON from stored results (no IBKR) so realized volatility uses the
    # settlement curve that the futures job and pricing/sync.py committed after this run's options snapshot.
    # TWS runs on the collector host, so --job futures skips on the dashboard host. The CL settlements
    # carried by imported options-collector quotes become canonical contract curves without IBKR; the job republishes
    # pricing only when it retained a new session.
    # Curves the collector host's futures job sent over wire schema 2 are published after each import;
    # this catches up an interrupted publish before the fallback backfill runs. Direct settlements always outrank the
    # backfill's derived ones (pricing/contracts.select_settlements), whatever order they arrive in.
    "sync_options.py --job futures-publish": Step(
        "sync_options.py", 300, ("--job", "futures-publish")
    ),
    "sync_options.py --job futures-backfill": Step(
        "sync_options.py", 300, ("--job", "futures-backfill")
    ),
    "sync_options.py --job publish": Step("sync_options.py", 300, ("--job", "publish")),
    # Market-change/anomaly signals over the committed catalog, pricing and recorded consensus.
    # Incremental; a first run or configuration change is a full rebuild.
    "market_signals/sync.py": Step("market_signals/sync.py", 1800),
    # Candidate trading-signal registry evaluated against the existing engines. Reads their stores
    # read-only and appends one live evaluation to its own history database; never backfills.
    "trading_signals/sync.py": Step("trading_signals/sync.py", 600),
    # The full assessment includes the cold freeze of newly published customs
    # history. On production the energy audit and fundamentals pass alone took 36 minutes.
    "assessment/prepare.py": Step("assessment/prepare.py", ASSESSMENT_TIMEOUT),
}


def _steps(timeout, *scripts):
    return tuple(Step(script, timeout) for script in scripts)


def _registered_steps(tier):
    return tuple(
        Step(
            script,
            spec["timeout"],
            tuple(spec.get("args", ())),
            spec.get("model_input", True),
        )
        for script, spec, owner_tier in collectors(collection_config(), "step")
        if owner_tier == tier
    )


def _energy_catalog_scope(tier, *additional):
    owners = {
        spec["source"]
        for _, spec, owner_tier in collectors(collection_config(), "energy")
        if tier == owner_tier
    }
    sources = {row["id"]: row for row in collection_config()["sources"]}
    return tuple(
        dict.fromkeys(
            dataset
            for source in (*additional, *(sid for sid in sources if sid in owners))
            for dataset in sources[source].get("catalog", ())
        )
    )


FAST = Tier(
    "fast",
    "Trading-critical and intraday data: prices, EIA weekly, COT, rigs, options, "
    "weather/disruptions, assessment",
    # Options history: a full-chain snapshot with gamma + volatility analytics, collected
    # only inside the configured schedule windows (morning / intraday / post-settlement) and once per window;
    # every other fast run exits 'not_due' at once. Futures curves run after it so its fresh underlying quotes
    # are reused; pricing/sync.py (collection) then publishes them.
    # The settlements job fills missing CL settlement sessions for realized volatility from verified IBKR daily
    # bars; it contacts IBKR only when a gap exists and at most every 12 hours.
    # futures-history keeps incremental daily bars of the listed curve contracts (at most every 12 hours), catalog
    # refreshes the MCL contract metadata the portfolio needs (at most weekly), equity-history requests the adjusted XOP
    # closes once per weekday close (WTI vs oil equities). Each job has its own IBKR client id.
    # The ibkr_futures source runs the futures job alone (options:futures) every 15 minutes.
    options=(
        Step("sync_options.py", 1800, ("--job", "snapshot", "--if-due")),
        # ES 0DTE and next-session options follow CL in the same three slots.
        Step(
            "sync_options.py", 600, ("--job", "snapshot", "--symbol", "ES", "--if-due")
        ),
        Step("sync_options.py", 300, ("--job", "futures", "--no-prepare")),
        Step("sync_options.py", 600, ("--job", "settlements")),
        Step("sync_options.py", 900, ("--job", "futures-history", "--if-due")),
        Step("sync_options.py", 300, ("--job", "equity-history", "--if-due")),
        # 15-min CL/BZ front-month bars for the weekly price panel (pricing/futures_intraday.py): one small
        # incremental request per product per 15 minutes while Globex trades; yields to the options lane.
        Step("sync_options.py", 300, ("--job", "futures-intraday", "--if-due")),
        Step(
            "sync_options.py", 600, ("--job", "catalog", "--symbol", "MCL", "--if-due")
        ),
        # Bounded chains still wait on the shared quote lines and DuckDB writers.
        *(
            Step(
                "sync_options.py",
                600,
                ("--job", "snapshot", "--symbol", symbol, "--if-due"),
            )
            for symbol in ("NG", "HG", "GC", "SI", "ZC", "ZW", "ZS")
        ),
    ),
    collection=(
        Step("eia/90_sync_all_eia.py", 900),
        Step("eia/gas_weekly.py", 900, model_input=False),
        Step(
            "pricing/sync.py", 1800
        ),  # EIA spot history, futures contract prices, cracks
        *_steps(
            900,
            "market_context/sync.py",
            "cftc/40_sync_disaggregated.py",
            "cftc/41_cl_nymex.py",
            "cftc/42_brent_ice.py",
            # Futures-and-options combined COT (separate report, separate files).
            "cftc/43_sync_combined.py",
        ),
    )
    + _registered_steps("fast"),
    fast_sources=monitoring_sources("fast"),
    energy_sources=energy_sources_for_tier("fast"),
    energy_scope=_energy_catalog_scope(
        "fast", "eia_weekly", "cftc_cot", "ice_cot", "baker_hughes"
    ),
    stages=(
        "weather/gfs_sync.py",
        "events/sync.py",
        "events/sync.py --reactions-only",
        "fast/build_infrastructure_status.py",
        ENERGY,
        "market_context/prepare.py",
        "sync_options.py --job futures-publish",
        "sync_options.py --job futures-backfill",
        "sync_options.py --job publish",
        "market_signals/sync.py",
        "trading_signals/sync.py",
        "equities/scheduled.py",
        "equities/options_scheduled.py",
        "options/volatility/scheduled.py",
        "assessment/prepare.py",
    ),
)

DAILY = Tier(
    "daily",
    "Slower daily sources: China, national statistics, PortWatch, shipping, notices, gas, aviation",
    collection=_steps(
        3600,
        "eia/petroleum.py",
        "eia/petroleum_validate.py",
        "steo/sync.py",
        "official_production/sync.py",
        "official_production/validate.py",
        "asian_oil/sync.py",
        "asian_oil/validate.py",
        "mysteel/90_sync_all_mysteel.py",
        "gacc/90_sync_all_gacc.py",
        "asof/62_release_date_audit.py",
        # Bounded US Census customs backfill; a no-op until CENSUS_DAILY_BUDGET is set.
        "petroleum_trade/census_daily.py",
        # Bounded UN Comtrade history backfill; a no-op until COMTRADE_DAILY_BUDGET is set.
        "comtrade/backfill_daily.py",
        # Checks the configured Depth Archive or imports its verified recordings
        # (docs/market-depth.md). Writes backend.markets.market_depth.duckdb only.
        "market_depth/sync.py",
    )
    + (
        Step("eia/gas_monthly.py", 900, model_input=False),
        Step("eia/generation.py", 1800, model_input=False),
        Step("asof/wngsr_archive.py", 90, ("--current", "--apply"), model_input=False),
        Step("cftc/fx.py", 900, model_input=False),
        Step("cftc/bank_participation.py", 900, model_input=False),
        Step("macro_market/sync.py", 900, model_input=False),
        Step(
            "macro_market/sync_publisher_vintages.py",
            600,
            ("--recent-only",),
            model_input=False,
        ),
        Step("macro_market/sync_us.py", 900, model_input=False),
        Step("macro_market/sync_calendar.py", 900, model_input=False),
        Step("agriculture/sync.py", 1800, model_input=False),
        Step("metals/sync.py", 1200, model_input=False),
    )
    + _registered_steps("daily"),
    fast_sources=monitoring_sources("daily"),
    energy_sources=energy_sources_for_tier("daily"),
    energy_scope=EXCLUDE_SLOW,
    stages=(
        "fast/build_infrastructure_status.py",
        ENERGY,
        CURRENT_SNAPSHOT,
        "russian_seaborne/sync.py",
        "market_signals/sync.py",
        "trading_signals/sync.py",
        "assessment/prepare.py",
    ),
)

SLOW = Tier(
    "slow",
    "Weekly/monthly/heavy: JODI, EIA International, customs, Comtrade, Eurostat, annual history, satellite",
    collection=_steps(
        7200,
        "jodi/01_sync_primary.py",
        "jodi/02_sync_secondary.py",
        "jodi/10_crude_production.py",
        "jodi/11_crude_exports.py",
        "jodi/12_crude_imports.py",
        "jodi/13_crude_closing_stocks.py",
        "jodi/14_crude_stock_change.py",
        "jodi/15_crude_refinery_intake.py",
        "jodi/16_total_products_demand.py",
        "jodi/17_total_products_closing_stocks.py",
        "jodi/18_important_country_views.py",
        "jodi/19_jet_kerosene_demand.py",
        "jodi/20_product_trade.py",
        "jodi/inventories.py",
        # Point-in-time crude basket per captured release (no upstream request).
        "jodi/vintages.py",
        "eia/international.py",
        "eia/international_validate.py",
    )
    + (
        # Customs feeds the petroleum index, mirror and assessment stages.
        Step("petroleum_trade/sync.py", 7200, model_input=False),
        # Comparisons after JODI, domestic EIA (fast) and OPEC (daily) collection.
        Step("eia/international_prepare.py", 7200),
    )
    + _registered_steps("slow"),
    fast_sources=monitoring_sources("slow"),
    energy_sources=energy_sources_for_tier("slow"),
    energy_scope=None,
    stages=(
        "tanker_activity/sync.py",
        "fast/build_infrastructure_status.py",
        ENERGY,
        PETROLEUM_PREPARE,
        TRADE_MIRROR,
        "russian_seaborne/sync.py",
        "macro_market/sync_publisher_vintages.py",
        "market_signals/sync.py",
        "trading_signals/sync.py",
        "assessment/prepare.py",
    ),
)

TIERS = {tier.name: tier for tier in (FAST, DAILY, SLOW)}

# Energy catalog sources refreshed only by the slow tier. Faster tiers do not
# re-normalize them (JODI alone is millions of rows); the slow tier rebuilds all.
SLOW_ENERGY_SCOPE = _energy_catalog_scope("slow", "jodi", "eia_international")

FROZEN = frozen_jobs()

# Jobs that still run but whose failures are known/expected; shown in the summary.
CAVEATS = {
    "firms": "needs FIRMS_MAP_KEY; skipped without it",
}


def merged(*tiers, name="all", complete=False):
    """One pass over several tiers, keeping each list's order and dependencies."""

    def union(items):
        return tuple(dict.fromkeys(item for group in items for item in group))

    scopes = [tier.energy_scope for tier in tiers]
    scope = None if None in scopes else scopes[0] if len(set(scopes)) == 1 else None
    return Tier(
        name,
        "All tiers in one pass: " + ", ".join(tier.name for tier in tiers),
        collection=union(tier.collection for tier in tiers),
        fast_sources=union(tier.fast_sources for tier in tiers),
        energy_sources=union(tier.energy_sources for tier in tiers),
        energy_scope=scope,
        stages=tuple(
            stage for stage in STAGES if any(stage in tier.stages for tier in tiers)
        ),
        options=union(tier.options for tier in tiers),
        model=any(tier.model for tier in tiers),
        locks=tuple(tier.name for tier in tiers),
        complete=complete,
    )


ALL = merged(FAST, DAILY, SLOW, complete=True)


_MONITORING_JOBS = {
    step: key
    for key, spec, _ in collectors(collection_config(), "fast")
    for step in (spec["collect"], spec["validate"])
}


def job_name(step):
    """Resolve a monitoring step to the stable pipeline key for freezes and caveats."""
    return _MONITORING_JOBS.get(step, step)


def options_job(step):
    """'futures' for sync_options.py --job futures ...: the options:<job> selector of one IBKR step."""
    job = step.args[step.args.index("--job") + 1]
    if job == "snapshot" and "--symbol" in step.args:
        return f"{job}-{step.args[step.args.index('--symbol') + 1]}"
    return job


def focus_jobs(tier):
    """Job names --only accepts for a tier: collector scripts, fast:<source>, energy:<source>, options (every IBKR
    step) and options:<job> (one IBKR step)."""
    return (
        {step.script for step in tier.collection}
        | {f"fast:{name}" for name in tier.fast_sources}
        | {f"energy:{name}" for name in tier.energy_sources}
        | ({"options"} if tier.options else set())
        | {f"options:{options_job(step)}" for step in tier.options}
    )


def focused_options(tier, jobs, collection):
    """The IBKR steps a focused run selects. --no-prepare defers publishing the futures curves to pricing/sync.py
    later in the same run; without that collector the futures job publishes them itself, and --if-due applies the
    curve cadence of config/contract_prices.json (the ibkr_futures source asks every 15 minutes)."""
    steps = (
        tier.options
        if "options" in jobs
        else tuple(s for s in tier.options if f"options:{options_job(s)}" in jobs)
    )
    if any(step.script == "pricing/sync.py" for step in collection):
        return steps
    return tuple(
        replace(s, args=("--job", "futures", "--if-due"))
        if options_job(s) == "futures"
        else s
        for s in steps
    )


# Execution lanes: time-sensitive jobs of a tier that the scheduler runs beside that tier's other runs, so a long
# collector or stage (energy/sync.py, assessment/prepare.py) cannot make them miss their slot. A lane run holds the
# lock sync_<tier>_<lane> instead of sync_<tier>; it may contain only the lane's jobs, and those jobs carry their own
# per-job locks against overlap (sync_options.py: state/options_sync_<CL|FUTURES|...>.lock). See docs/collectors.md.
#   options      the CL options-chain snapshot slots (08:00 / 10:45 / 13:30 ET) and the light IBKR steps run with them.
#   market_data  pure IBKR history pulls (ibkr_futures_history, ibkr_equities): 15-min interval jobs with no stages
#                that must start regardless of whether the fast tier is blocked on energy/sync.py or assessment.
#   releases     weekly releases (EIA, COT) whose tier is still publishing earlier data ("busy_lane" in their config).
#   equity_market  equity price history, which yields to the options capture lane.
#   assessment   the one assessment/prepare.py run the scheduler starts for pending requests
#                (analytics/assessment/work_queue.py); no collector or IBKR step.
CRYPTO_LANES = {
    "crypto_current": {
        "crypto/sync_binance.py",
        "crypto/sync_kraken.py",
        "crypto/sync_hyperliquid.py",
        "crypto/sync_options.py",
    },
    "crypto_history": {"crypto/sync_history.py"},
}
LANES = {
    "options": "fast",
    "market_data": "fast",
    "releases": "fast",
    "assessment": "fast",
    "weather_forecast": "fast",
    "equity_market": "fast",
    "equity_options": "fast",
    "historical_volatility": "fast",
    "event_reactions": "fast",
    **dict.fromkeys(CRYPTO_LANES, "fast"),
}
# Lanes with stage-based entry points run exactly the stages listed here.
LANE_STAGES = {
    "assessment": ("assessment/prepare.py",),
    "weather_forecast": ("weather/gfs_sync.py",),
    "equity_market": ("equities/scheduled.py",),
    "equity_options": ("equities/options_scheduled.py",),
    "historical_volatility": ("options/volatility/scheduled.py",),
    "event_reactions": ("events/sync.py --reactions-only",),
}


def lane_tier(tier, lane):
    """``tier`` (already focused) as a run in ``lane``; raises ValueError for anything but the lane's own steps."""
    if LANES.get(lane) != tier.name:
        raise ValueError(f"no {lane!r} lane in the {tier.name} tier (lanes: {LANES})")
    if not tier.focused:
        raise ValueError("a lane runs only selected jobs (--only)")
    if tier.fast_sources or tier.energy_sources:
        raise ValueError(f"{lane} cannot run monitoring or energy source pipelines")
    if lane in CRYPTO_LANES:
        jobs = {step.script for step in tier.collection}
        if not jobs or jobs - CRYPTO_LANES[lane] or tier.options or tier.stages:
            raise ValueError(f"{lane} runs only its Crypto collector jobs")
        tier = replace(tier, model=False)
    elif lane == "releases":
        if not tier.collection or tier.options:
            raise ValueError(f"{lane} runs only release collectors and their stages")
        # Without stages the busy tier run still builds the model and publishes this data.
        tier = replace(tier, model=tier.model and bool(tier.stages))
    elif lane in LANE_STAGES:
        stages = LANE_STAGES[lane]
        if tier.collection or tier.options or tier.model or tier.stages != stages:
            raise ValueError(f"{lane} runs only {', '.join(stages)}")
    elif tier.collection or tier.stages or tier.model or not tier.options:
        raise ValueError(f"{lane} runs IBKR options jobs only")
    return replace(tier, lane=lane, description=f"{tier.description} [{lane} lane]")


def focus(tier, jobs=(), stages=(), scope=()):
    """The part of ``tier`` that refreshes a few sources (``sync_<tier>.py --only ...``).

    Collectors keep the tier's order. The model is rebuilt only when a collector
    supplying model inputs runs; stages are the listed subset of the tier's stages, in tier order;
    ``scope`` lists the catalog sources energy/sync.py normalizes.
    """
    jobs, stages = set(jobs), set(stages)
    unknown = sorted(jobs - focus_jobs(tier)) + sorted(stages - set(tier.stages))
    if unknown:
        raise ValueError(f"not in the {tier.name} tier: " + ", ".join(unknown))
    collection = tuple(step for step in tier.collection if step.script in jobs)
    return replace(
        tier,
        description=f"{tier.description} (focused: {', '.join(sorted(jobs | stages)) or 'nothing'})",
        collection=collection,
        fast_sources=tuple(
            name for name in tier.fast_sources if f"fast:{name}" in jobs
        ),
        energy_sources=tuple(
            name for name in tier.energy_sources if f"energy:{name}" in jobs
        ),
        energy_scope=tuple(dict.fromkeys(scope)),
        stages=tuple(name for name in tier.stages if name in stages),
        options=focused_options(tier, jobs, collection),
        model=tier.model and any(step.model_input for step in collection),
        complete=False,
        focused=True,
    )


def sources_for_run(root, tier):
    """Source ids (config/data_sources.json) whose jobs this focused run collected: what the request is for."""
    jobs = (
        {step.script for step in tier.collection}
        | {f"fast:{name}" for name in tier.fast_sources}
        | {f"energy:{name}" for name in tier.energy_sources}
    )
    try:
        sources = source_rows(read_config(root))
    except (OSError, ValueError):
        return []
    return sorted(
        source["id"] for source in sources if jobs & set(source.get("jobs") or [])
    )
