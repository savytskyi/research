"""Data feasibility audit for historical signal research (Phase A).

Every catalog metric maps to one input source. Each source declares how far a historical evaluation can be trusted and
measures its coverage from the stores themselves (earliest and latest observation, release vintages, release timing):

  pit           point in time: genuine release vintages, or market prices that are never revised and were public at
                the instant used (STEO archive, OVX closes)
  partial       release timing is reconstructable but values are today's vintage, or the series is a stated substitute
                for the live basis (WPSR, CFTC, EIA archival CL contract ranks)
  revised       exploratory only: today's vintage and publication timing that cannot be verified (EIA spot crack
                assessments)
  insufficient  no usable history (consensus, CL options, listed CL1 − CL6, engine readings built on listed spreads)

A rule's class comes from its condition trees: activation decides it (a leaf on an insufficient source makes the rule
partial at best when the activation can still be decided through other leaves, and insufficient when it cannot); a
confirmation that cannot be reconstructed downgrades the rule to partial, and its events are activation onsets.
"""

import json
from pathlib import Path

from backend.storage.path_io import data_exists, read_data_rows

from .metrics import CATALOG
from .registry import SECTIONS, walk

CLASSES = ("pit", "partial", "revised", "insufficient")
CLASS_LABEL = dict(
    pit="Point-in-time testable",
    partial="Partially reconstructable",
    revised="Revised-data exploratory only",
    insufficient="Insufficient data",
)

SOURCES = {
    "wpsr": dict(
        label="EIA Weekly Petroleum Status Report (stocks, product supplied, utilization)",
        cls="partial",
        series=[
            "WCESTUS1",
            "W_EPC0_SAX_YCUOK_MBBL",
            "WGTSTUS1",
            "WDISTUS1",
            "WKJSTUS1",
            "WGFUPUS2",
            "WDIUPUS2",
            "WKJUPUS2",
            "WPULEUS3",
        ],
        vintages="Dated publisher editions for selected U.S. stock series; other WPSR inputs have limited local revision history",
        reconstruction="Inventory Intelligence replayed at each WPSR release instant (events schedule from 2010, Wednesday 10:30 ET "
        "rule before; holiday-delayed releases before 2010 may be counted one day early)",
        limitations="Weekly stock estimates are rarely revised, but the revisions are not stored before October 2026; seasonal "
        "statistics use today's values for the comparison years too.",
        licensing="EIA public data",
    ),
    "wpsr_consensus": dict(
        label="Pre-release WPSR consensus (events database)",
        cls="insufficient",
        vintages="Only consensus entered before the release counts (quality pre_release)",
        reconstruction="None: there is no historical consensus to replay",
        limitations="No pre-release consensus has been recorded; a backfilled figure is not a genuine expectation.",
        licensing="Consensus surveys (Reuters, Bloomberg, WSJ) are licensed; none is collected",
    ),
    "steo_oecd": dict(
        label="EIA STEO OECD commercial stocks (archived releases)",
        cls="pit",
        vintages="Every archived STEO release",
        reconstruction="Inventory Intelligence as_of uses the releases published by then",
        limitations="Monthly and lagging; used only inside the weekly tightness outcome.",
        licensing="EIA public data",
    ),
    "tightness": dict(
        label="Inventory Intelligence tightness outcome (WPSR + STEO OECD)",
        cls="partial",
        vintages="As its inputs",
        reconstruction="Inventory Intelligence replay",
        limitations="Inherits the WPSR current-vintage caveat.",
        licensing="EIA public data",
    ),
    "steo": dict(
        label="EIA Short-Term Energy Outlook (archived monthly releases)",
        cls="pit",
        vintages="One archived release per month since 2004-08",
        reconstruction="Supply & Demand replayed at each release (end of "
        "the release day, New York)",
        limitations="Recent months in each release are EIA estimates (a confidence penalty).",
        licensing="EIA public data",
    ),
    "cl_archival": dict(
        label="EIA archival CL contract ranks 1-3 (RCLC1-RCLC3)",
        cls="partial",
        vintages="Exchange settlements: not revised",
        reconstruction="CL1 − CL2 and its weekly change from contract ranks; same-"
        "contracts change across rolls from the inferred CL expiry calendar",
        limitations="A substitute for the live listed basis (no contract IDs; rolls inferred). Ends 2024-04-05.",
        licensing="EIA public data (republished NYMEX settlements)",
    ),
    "cl_listed": dict(
        label="Listed CL curve (IBKR settlements, contracts 1-12)",
        cls="insufficient",
        vintages="Collected forward from 2026-10-09",
        reconstruction="None before collection; EIA ranks stop at contract 4",
        limitations="CL1 − CL6 has no history before October 2026.",
        licensing="Own IBKR market-data subscription (private use)",
    ),
    "ms_derived": dict(
        label="Market Structure reading and confirmation matrix",
        cls="insufficient",
        vintages="Computed live from listed spreads",
        reconstruction="None: built from listed CL1 − CL6 and live engines",
        limitations="Needs the listed curve history that does not exist yet.",
        licensing="Derived",
    ),
    "cracks_spot": dict(
        label="HO / RB cracks on the EIA spot basis (NYH diesel, NYH gasoline, WTI Cushing)",
        cls="revised",
        series=["nyh_diesel_crack", "nyh_gasoline_crack"],
        vintages="Current EIA vintage; EIA publication dates not recorded",
        reconstruction="market_structure spread_stats on the "
        "series truncated at each day",
        limitations="Spot assessments, not the listed HO/RB futures; EIA republishes them with a "
        "lag that is not modelled, and revisions are not stored.",
        licensing="EIA public data (assessments licensed from Refinitiv)",
    ),
    "cftc": dict(
        label="CFTC disaggregated COT, NYMEX CL managed money",
        cls="partial",
        vintages="Strict replay uses captured catalog editions. Reconstructed runs use the current file.",
        reconstruction="Estimated calendar releases with capture bounds for new reports and corrections. Shutdown backlogs wait for catch-up.",
        limitations="Release dates are estimated (the file has no actual release date); shutdown catch-up dates are conservative.",
        licensing="CFTC public data",
    ),
    "cl_options": dict(
        label="CL futures options IV and 25-delta skew (IBKR)",
        cls="insufficient",
        vintages="Collected forward from 2026-10-13",
        reconstruction="None",
        limitations="About ten daily observations; the rules "
        "need 200 (IV percentile) and 60 (skew percentile).",
        licensing="Own IBKR options data (private use); CME historical "
        "options data is licensed separately",
    ),
    "ovx": dict(
        label="Cboe OVX (USO ETF options)",
        cls="pit",
        vintages="Index closes are not revised",
        reconstruction="1-year percentile from the closes up to each day",
        limitations="A proxy (USO options), not CL options IV.",
        licensing="Cboe permission required. FRED collection has ended.",
    ),
}


def source_of(metric_id):
    if metric_id.endswith("consensus_surprise"):
        return "wpsr_consensus"
    if metric_id.startswith("inv.oecd."):
        return "steo_oecd"
    if metric_id == "inv.tightness.outcome":
        return "tightness"
    if metric_id.startswith("inv."):
        return "wpsr"
    if metric_id.startswith("sd."):
        return "steo"
    if metric_id.startswith("ms.cl1_cl2."):
        return "cl_archival"
    if metric_id.startswith("ms.cl1_cl6."):
        return "cl_listed"
    if metric_id.startswith(("ms.matrix.", "ms.structure.")):
        return "ms_derived"
    if metric_id.startswith(("ms.ho_crack.", "ms.rb_crack.")):
        return "cracks_spot"
    if metric_id.startswith("pos."):
        return "cftc"
    if metric_id.startswith("vol.ovx"):
        return "ovx"
    if metric_id.startswith("vol."):
        return "cl_options"
    raise KeyError(metric_id)


def worst(classes):
    return max(classes, key=CLASSES.index) if classes else "pit"


# Structural classification ------------------------------------------------------------------------------------------
class Structure:
    def __init__(self, cfg):
        self.by_id = {s["id"]: s for s in cfg["signals"]}
        self.memo = {}

    def decidable(self, node):
        """Can this condition still be true historically? (Insufficient leaves are always unknown.)"""
        if node is None:
            return True
        for kind in ("all", "none"):
            if kind in node:
                return all(self.decidable(c) for c in node[kind])
        if "any" in node:
            return any(self.decidable(c) for c in node["any"])
        if "at_least" in node:
            return sum(1 for c in node["of"] if self.decidable(c)) >= node["at_least"]
        if "not" in node:
            return self.decidable(node["not"])
        if "signal" in node:
            return self.rule(node["signal"])["reaches_active"]
        return SOURCES[source_of(node["metric"])]["cls"] != "insufficient" and (
            not isinstance(node.get("value"), dict)
            or SOURCES[source_of(node["value"]["metric"])]["cls"] != "insufficient"
        )

    def leaves(self, node):
        """Metric ids under a condition, components' activation and confirmation included."""
        out = set()
        for leaf in walk(node):
            if "metric" in leaf:
                out.add(leaf["metric"])
                if isinstance(leaf.get("value"), dict):
                    out.add(leaf["value"]["metric"])
            else:
                s = self.by_id[leaf["signal"]]
                out |= self.leaves(s["activation"]) | self.leaves(s.get("confirmation"))
        return out

    def rule(self, sid):
        if sid in self.memo:
            return self.memo[sid]
        s = self.by_id[sid]
        act, conf, inv = (self.leaves(s.get(k)) for k in SECTIONS)
        act_ok = self.decidable(s["activation"])
        conf_ok = (
            self.decidable(s.get("confirmation")) if s.get("confirmation") else True
        )
        inv_ok = (
            self.decidable(s.get("invalidation")) if s.get("invalidation") else True
        )
        act_classes = [SOURCES[source_of(m)]["cls"] for m in act]
        usable = [c for c in act_classes if c != "insufficient"]
        notes, reason = [], None
        stuck = sorted(
            {
                leaf["signal"]
                for leaf in walk(s["activation"])
                if "signal" in leaf and not self.rule(leaf["signal"])["reaches_active"]
            }
        )
        if stuck:
            notes.append(
                f"References {', '.join(stuck)}, that cannot become active historically (no history for "
                "their activation or confirmation)."
            )
        if not act_ok:
            cls = "insufficient"
            missing = sorted(
                {
                    SOURCES[source_of(m)]["label"]
                    for m in act
                    if SOURCES[source_of(m)]["cls"] == "insufficient"
                }
            )
            reason = (
                "The activation cannot be decided historically: "
                + "; ".join(
                    ([f"no history for {', '.join(missing)}"] if missing else [])
                    + (
                        [
                            f"component{'s' if len(stuck) > 1 else ''} {', '.join(stuck)} can never be active"
                        ]
                        if stuck
                        else []
                    )
                )
                + "."
            )
        else:
            cls = worst(usable)
            if "insufficient" in act_classes:
                cls = worst([cls, "partial"])
                notes.append(
                    "Some activation inputs have no history; the rule can only trigger through the others, and is "
                    "unknown (never inactive) when they do not hold."
                )
            if s.get("confirmation") and not conf_ok:
                cls = worst([cls, "partial"])
                notes.append(
                    "The confirmation cannot be reconstructed: events are activation onsets (the live rule would "
                    'stay "awaiting confirmation").'
                )
            elif s.get("confirmation") and any(
                SOURCES[source_of(m)]["cls"] == "insufficient" for m in conf
            ):
                cls = worst([cls, "partial"])
                notes.append(
                    "Part of the confirmation has no history; it is decided through the remaining inputs."
                )
        if s.get("invalidation") and not inv_ok:
            notes.append(
                "The invalidation cannot be reconstructed; episodes end only when activation lapses or expires."
            )
        event_basis = (
            "confirmed" if (not s.get("confirmation") or conf_ok) else "activated"
        )
        self.memo[sid] = dict(
            cls=cls,
            reason=reason,
            reaches_active=act_ok and conf_ok,
            activation_decidable=act_ok,
            confirmation_decidable=conf_ok,
            invalidation_decidable=inv_ok,
            event_basis=event_basis,
            notes=notes,
            inputs=dict(
                activation=sorted(act),
                confirmation=sorted(conf),
                invalidation=sorted(inv),
            ),
        )
        return self.memo[sid]


# Measured coverage --------------------------------------------------------------------------------------------------
def _csv_range(path, date_col, value_col=None):
    first = last = None
    n = 0
    if not data_exists(path):
        return dict(first=None, last=None, observations=0, reason=f"{path} not found")
    for r in read_data_rows(path):
        if value_col and r.get(value_col) in (None, ""):
            continue
        d = r[date_col][:10]
        first = d if first is None or d < first else first
        last = d if last is None or d > last else last
        n += 1
    return dict(first=first, last=last, observations=n)


def measure(root):
    """{source id: measured coverage} read from the stores (never from documentation)."""
    from .store import dataset_read

    root = Path(root)
    out = {}
    with dataset_read(root, "energy.catalog") as db:
        archive = db.execute(
            """SELECT count(*), min(period), max(period) FROM historical_vintages
            WHERE source_dataset='EIA/WPSR/table1' AND availability_quality='publisher_edition_date'
            AND series_id IN (SELECT id FROM series WHERE source='EIA' AND source_series_id='WCESTUS1')"""
        ).fetchone()
        series = {}
        for sid in SOURCES["wpsr"]["series"]:
            row = db.execute(
                """SELECT min(r.period), max(r.period), count(DISTINCT r.period), count(*) FROM observation_revisions r
                JOIN series s ON s.id = r.series_id WHERE s.source = 'EIA' AND s.source_series_id = ?""",
                (sid,),
            ).fetchall()[0]
            series[sid] = dict(
                first=row[0],
                last=row[1],
                observations=row[2],
                stored_revisions=row[3] - row[2],
            )
    with dataset_read(root, "events") as ev:
        sched = ev.execute(
            "SELECT count(*), min(reference_period), max(reference_period) FROM events WHERE event_type='eia_wpsr'"
        ).fetchall()[0]
        first_release = ev.execute("""SELECT count(*) FROM event_metrics m JOIN events e ON e.id = m.event_id
            WHERE e.event_type = 'eia_wpsr' AND m.metric = 'crude_inventories' AND m.actual_quality = 'first_release' AND e.released_basis='schedule_confirmed' """).fetchall()[
            0
        ][0]
        consensus = ev.execute(
            "SELECT count(*), sum(CASE WHEN quality = 'pre_release' THEN 1 ELSE 0 END) FROM expectation_entries"
        ).fetchall()[0]
    crude = series["WCESTUS1"]
    out["wpsr"] = dict(
        first=crude["first"],
        last=crude["last"],
        observations=crude["observations"],
        series=series,
        release_schedule=dict(weeks=sched[0], first=sched[1], last=sched[2]),
        first_release_weeks=first_release,
        publisher_editions=dict(
            observations=archive[0], first=archive[1], last=archive[2]
        ),
        release_vintages=f"{archive[0]} publisher editions of U.S. commercial crude stocks; "
        f"{first_release} locally corroborated first-release weeks; {sched[0]} schedule entries",
    )
    out["wpsr_consensus"] = dict(
        first=None,
        last=None,
        observations=consensus[1] or 0,
        entries=consensus[0],
        release_vintages=f"{consensus[1] or 0} pre-release consensus entries",
    )
    from backend.analytics.supply_demand.data import steo_index

    entries, _ = steo_index(root)
    rel = sorted(v["released"] for v in entries)
    steo = dict(
        first=rel[0] if rel else None,
        last=rel[-1] if rel else None,
        observations=len(rel),
        release_vintages=f"{len(rel)} archived monthly releases",
    )
    out["steo"] = out["steo_oecd"] = steo
    out["tightness"] = dict(
        first=crude["first"],
        last=crude["last"],
        observations=crude["observations"],
        release_vintages="as WPSR and STEO",
    )
    ranks = {
        n: _csv_range(root / f"data/clean/eia/pricing_wti_m{n}.csv", "period", "value")
        for n in (1, 2, 3)
    }
    out["cl_archival"] = dict(
        first=ranks[2]["first"],
        last=ranks[2]["last"],
        observations=ranks[2]["observations"],
        ranks=ranks,
        release_vintages="exchange settlements (not revised)",
    )
    listed = {}
    for r in read_data_rows(root / "data/derived/pricing/contract_history.csv"):
        if r["product"] == "CL":
            listed.setdefault(int(r["rank"]), set()).add(r["date"])
    six = sorted(listed.get(6, ()))
    out["cl_listed"] = dict(
        first=six[0] if six else None,
        last=six[-1] if six else None,
        observations=len(six),
        sessions_by_rank={k: len(v) for k, v in sorted(listed.items())},
        release_vintages="settlements",
    )
    out["ms_derived"] = dict(out["cl_listed"], release_vintages="computed live only")
    cracks = {}
    try:
        from backend.analytics.market_structure.data import Pricing

        pricing = Pricing(root)
        for key in SOURCES["cracks_spot"]["series"]:
            found = pricing.series(key)
            pts = [p for p in (found[1] if found else []) if p["value"] is not None]
            cracks[key] = dict(
                first=pts[0]["date"] if pts else None,
                last=pts[-1]["date"] if pts else None,
                observations=len(pts),
            )
    except (
        Exception
    ) as error:  # pricing artifacts missing: report, never fail the audit
        cracks["error"] = f"{type(error).__name__}: {error}"
    d = cracks.get("nyh_diesel_crack") or {}
    out["cracks_spot"] = dict(
        first=d.get("first"),
        last=d.get("last"),
        observations=d.get("observations", 0),
        series=cracks,
        release_vintages="none stored (current EIA vintage)",
    )
    cftc = _csv_range(
        root / "data/clean/cftc/cl_nymex.csv", "observation_date", "managed_money_long"
    )
    actual = sum(
        1
        for r in read_data_rows(root / "data/clean/cftc/cl_nymex.csv")
        if r.get("release_date")
    )
    out["cftc"] = dict(
        cftc,
        release_vintages=f"{actual} reports with an actual release date; the rest estimated (Tuesday + 3 days)",
    )
    try:
        vol = json.loads((root / "data/derived/options/volatility_cl.json").read_text())
        days = sorted({h["tradingDate"] for h in vol.get("history") or []})
    except (OSError, ValueError):
        days = []
    out["cl_options"] = dict(
        first=days[0] if days else None,
        last=days[-1] if days else None,
        observations=len(days),
        release_vintages="own daily collection",
    )
    out["ovx"] = dict(
        first=None, last=None, observations=0, release_vintages="unavailable"
    )
    return out


def audit(cfg, root, coverage=None):
    """Per-rule feasibility (without event counts, which come from the reconstruction)."""
    coverage = coverage or measure(root)
    st = Structure(cfg)
    rules = []
    for s in cfg["signals"]:
        r = st.rule(s["id"])
        all_inputs = sorted(
            set(r["inputs"]["activation"])
            | set(r["inputs"]["confirmation"])
            | set(r["inputs"]["invalidation"])
        )
        sources = sorted({source_of(m) for m in all_inputs})
        inputs = [
            dict(
                metric=m,
                label=CATALOG[m]["label"],
                cadence=CATALOG[m]["cadence"],
                source=source_of(m),
                cls=SOURCES[source_of(m)]["cls"],
                role=[k for k in SECTIONS if m in r["inputs"][k]],
            )
            for m in all_inputs
        ]
        cov = {k: coverage.get(k, {}) for k in sources}
        usable = [
            cov[k]
            for k in sources
            if SOURCES[k]["cls"] != "insufficient" and cov[k].get("first")
        ]
        rules.append(
            dict(
                id=s["id"],
                cls=r["cls"],
                label=CLASS_LABEL[r["cls"]],
                reason=r["reason"],
                event_basis=r["event_basis"],
                notes=r["notes"],
                activation_decidable=r["activation_decidable"],
                confirmation_decidable=r["confirmation_decidable"],
                invalidation_decidable=r["invalidation_decidable"],
                inputs=inputs,
                sources=[
                    dict(
                        id=k,
                        label=SOURCES[k]["label"],
                        cls=SOURCES[k]["cls"],
                        coverage=cov[k],
                        vintages=SOURCES[k]["vintages"],
                        reconstruction=SOURCES[k]["reconstruction"],
                        limitations=SOURCES[k]["limitations"],
                        licensing=SOURCES[k]["licensing"],
                    )
                    for k in sources
                ],
                joint_first=max(c["first"] for c in usable) if usable else None,
                joint_last=min(c["last"] for c in usable) if usable else None,
                point_in_time=r["cls"] == "pit",
            )
        )
    return dict(
        classes=CLASS_LABEL,
        sources={k: dict(v, coverage=coverage.get(k)) for k, v in SOURCES.items()},
        rules=rules,
    )
