"""EU-27 crude oil inventories split into commercial and EU emergency stocks (Eurostat nrg_stk_oilm, monthly).

Config: config/inventory_intel.json ``eu_crude.breakdown`` ("Commercial and emergency
breakdown"). Builds on inventory_intel/eu_crude.py: the same stored member snapshots, EU-27 rule (a month counts only
when all 27 members report a number), unit conversion and seasonal statistics.

Categories (Eurostat Monthly Oil Statistics questionnaire, reporting instructions Ver 2026.3; Directive 2009/119/EC):

- Commercial, STKCL_EUE_NAT_CEO_DIR (Table 5c): stocks held by economic operators on national territory that are not a
  requirement under the Directive (Art. 2(k), reported under Art. 14). Commercial and emergency stocks are mutually
  exclusive by definition.
- EU emergency, STKCL_EUE_NAT (Table 5b, EU-a): emergency stocks on national territory = government (EU-g) + central
  stockholding entity (EU-h) + obligated/delegated economic operators (EU-ie) + held for other member states (EU-b) +
  known EU destination (EU-c). Holder is not the criterion: obligated company stocks are emergency stocks.
- Total, STKCL_NAT (Table 5, a): every crude stock on national territory.

Both components are reported directly; nothing is derived as "total minus emergency". On the reporting formula of
Table 5c (commercial = Table 5 (d..i) - (EU-g + EU-h + EU-ie)), the three relate as

    total = emergency + commercial + non-EU (held for, or destined to, countries outside the EU: (b - EU-b) + (c - EU-c))

per member and month. Members do not all report on that formula, so the residual is computed and shown, never forced
to zero, and the components are never added up to stand in for the total.

Interpretation (commercial vs emergency direction) is produced only when both components have the same latest month,
the previous month is complete for both and that month is not stale.
"""

from datetime import date

from .eu_crude import (
    MONTHS,
    SOURCE_URL,
    InputError,
    aggregate,
    kt_to_mb,
    load_members,
    member_name,
    scope_payload,
    validate,
)
from backend.common.seasonal_dates import add_months

ROLES = ("commercial", "emergency", "total")
RECONCILIATION_KEYS = (
    "held_for_others",
    "known_foreign_destination",
    "eu_held_for_others",
    "eu_known_foreign_destination",
)


def validate_breakdown(b):
    roles = [c["id"] for c in b["components"]]
    if sorted(roles) != sorted(ROLES):
        raise ValueError(
            "eu_crude.breakdown: components are exactly commercial, emergency and total"
        )
    flows = [c["stk_flow"] for c in b["components"]] + [
        b["reconciliation_flows"][k] for k in RECONCILIATION_KEYS
    ]
    if len(set(flows)) != len(flows) or not all(f.startswith("STKCL_") for f in flows):
        raise ValueError(
            "eu_crude.breakdown: every component and reconciliation flow is a distinct closing-stock flow"
        )
    if b["stable_mb"] <= 0 or b["stale_after_months"] < 1 or b["change_months"] < 1:
        raise ValueError(
            "eu_crude.breakdown: stable_mb, stale_after_months and change_months must be positive"
        )


def months_between(period, today):
    """Whole months from YYYY-MM to today's month."""
    return (today.year * 12 + today.month) - (int(period[:4]) * 12 + int(period[5:7]))


def direction(change, stable):
    if change is None:
        return None
    return "draw" if change <= -stable else "build" if change >= stable else "stable"


HEADLINES = {
    ("draw", "build"): "Commercial draw while emergency stocks build",
    ("draw", "stable"): "Commercial draw; emergency stocks stable",
    ("draw", "draw"): "Both commercial and emergency stocks falling",
    ("stable", "draw"): "Emergency draw while commercial stocks stay stable",
    ("build", "draw"): "Emergency draw while commercial stocks build",
    ("stable", "build"): "Emergency build; commercial stocks stable",
    ("build", "build"): "Both commercial and emergency stocks rising",
    ("build", "stable"): "Commercial build; emergency stocks stable",
    ("stable", "stable"): "Commercial and emergency stocks broadly unchanged",
}


def fmt(mb):
    return f"{'+' if mb > 0 else '−' if mb < 0 else ''}{abs(mb):.1f} mb"


def label(period):
    return f"{MONTHS[int(period[5:7]) - 1]} {period[:4]}"


def reading(kind, commercial, emergency, unreconciled, stable, start, end, drivers=()):
    """One interpretation over start..end from the two component changes (mb).

    unreconciled: change in (total - non-EU - emergency - commercial) over the period, mb; drivers: [(member, mb)].
    Withheld when that reporting inconsistency is at least as large as both component changes (the split would be
    noise); otherwise a caveat names it when it reaches the stable threshold."""
    c, e = direction(commercial, stable), direction(emergency, stable)
    who = f" ({', '.join(f'{n} {fmt(x)}' for n, x in drivers)})" if drivers else ""
    caveats = []
    if unreconciled is None:
        caveats.append(
            "The reconciliation with total stocks is not available for this period, so the split could not be checked."
        )
    elif abs(unreconciled) >= stable and abs(unreconciled) >= max(
        abs(commercial), abs(emergency)
    ):
        return dict(
            withheld(
                kind,
                f"over {label(start)} → {label(end)} the components disagree with total stocks by "
                f"{abs(unreconciled):.1f} mb{who}, at least as much as either component moved "
                f"(commercial {fmt(commercial)}, EU emergency {fmt(emergency)})",
            ),
            start=start,
            end=end,
            commercial=commercial,
            emergency=emergency,
            unreconciled=unreconciled,
        )
    elif abs(unreconciled) >= stable:
        caveats.append(
            f"Commercial plus emergency {'rose' if unreconciled < 0 else 'fell'} {abs(unreconciled):.1f} mb more than "
            f"total stocks (less non-EU stocks) did{who}: member reporting inconsistencies, so read the split with care."
        )
    return dict(
        available=True,
        kind=kind,
        start=start,
        end=end,
        commercial=commercial,
        emergency=emergency,
        commercial_direction=c,
        emergency_direction=e,
        unreconciled=unreconciled,
        headline=HEADLINES[(c, e)],
        text=f"{label(start)} → {label(end)}: commercial {fmt(commercial)}, EU emergency {fmt(emergency)} "
        f"(EU-27 crude, ±{stable:g} mb counts as stable).",
        caveats=caveats,
    )


def withheld(kind, reason):
    return dict(available=False, kind=kind, reason=reason)


def build_breakdown(root, cfg, today=None):
    eu = cfg["eu_crude"]
    validate(eu)
    b = eu["breakdown"]
    validate_breakdown(b)
    today = today or date.today()
    comps = {c["id"]: c for c in b["components"]}
    rec = b["reconciliation_flows"]
    flows = [comps[r]["stk_flow"] for r in ROLES] + [
        rec[k] for k in RECONCILIATION_KEYS
    ]
    members_data = load_members(
        root, eu, flows, cache_name="eu_crude_breakdown_members.json"
    )
    stored = [d for d in members_data.values() if d["available"]]
    if not stored:
        raise InputError(
            "no Eurostat nrg_stk_oilm snapshots are stored (python -m backend.collectors.eurostat.sync)"
        )
    members, factor, stable = eu["members"], eu["barrels_per_tonne"], b["stable_mb"]
    seasonal_cfg = dict(eu, windows=[b["window"]])
    components = []
    for role in ROLES:
        c = comps[role]
        payload = scope_payload(c, members_data, seasonal_cfg)
        payload.update(
            role=role,
            eurostat_label=c["eurostat_label"],
            questionnaire=c["questionnaire"],
        )
        if payload["available"]:
            age = months_between(payload["latest"]["period"], today)
            payload.update(age_months=age, stale=age > b["stale_after_months"])
        components.append(payload)
    by_role = {c["role"]: c for c in components}

    # Per member and month: {flow: kt}, only reported numbers.
    def series(flow):
        return {
            m: {
                p: v
                for p, (v, _) in (
                    members_data[m]["flows"].get(flow, {})
                    if members_data[m]["available"]
                    else {}
                ).items()
                if v is not None
            }
            for m in members
        }

    s = {f: series(f) for f in flows}
    totals = {}
    for f in flows:
        complete, _ = aggregate(s[f], members)
        totals[f] = dict(complete)
    f_com, f_eme, f_tot = (comps[r]["stk_flow"] for r in ROLES)

    def non_eu(m, p):
        v = [s[rec[k]][m].get(p) for k in RECONCILIATION_KEYS]
        if any(x is None for x in v):
            return None
        return (v[0] - v[2]) + (v[1] - v[3])

    def recon(p):
        """EU-27 reconciliation for month p in kt (None when a component is incomplete)."""
        if not all(p in totals[f] for f in (f_com, f_eme, f_tot)):
            return None
        gap = totals[f_tot][p] - totals[f_eme][p] - totals[f_com][p]
        ne = [non_eu(m, p) for m in members]
        out = dict(
            period=p,
            total=totals[f_tot][p],
            emergency=totals[f_eme][p],
            commercial=totals[f_com][p],
            gap=gap,
            non_eu=None,
            unreconciled=None,
            members=[],
            by_member={},
        )
        if any(x is None for x in ne):
            out["non_eu_reason"] = (
                "held-for-others / known-destination flows incomplete: "
                + ", ".join(m for m, x in zip(members, ne) if x is None)
            )
            return out
        out.update(non_eu=sum(ne), unreconciled=gap - sum(ne))
        for m, x in zip(members, ne):
            r = s[f_tot][m][p] - s[f_eme][m][p] - s[f_com][m][p] - x
            out["by_member"][m] = r
            if abs(r) >= 0.5:
                out["members"].append(
                    dict(
                        geo=m,
                        name=member_name(m),
                        unreconciled_kt=r,
                        unreconciled_mb=kt_to_mb(r, factor),
                    )
                )
        out["members"].sort(key=lambda r: -abs(r["unreconciled_kt"]))
        return out

    mb = lambda kt: None if kt is None else kt_to_mb(kt, factor)

    def recon_mb(r):
        if r is None:
            return None
        r = {k: v for k, v in r.items() if k != "by_member"}
        return dict(
            r,
            **{
                k: mb(r[k])
                for k in (
                    "total",
                    "emergency",
                    "commercial",
                    "gap",
                    "non_eu",
                    "unreconciled",
                )
            },
            total_kt=r["total"],
            emergency_kt=r["emergency"],
            commercial_kt=r["commercial"],
            unreconciled_kt=r["unreconciled"],
        )

    aligned = sorted(set(totals[f_com]) & set(totals[f_eme]) & set(totals[f_tot]))
    recs = {p: recon(p) for p in aligned}
    changes = []
    for p in aligned:
        q = add_months(p, -1)
        if q not in recs:
            continue
        a, z = recs[q], recs[p]
        d = lambda k: None if a[k] is None or z[k] is None else mb(z[k] - a[k])
        changes.append(
            dict(
                period=p,
                previous=q,
                commercial=d("commercial"),
                emergency=d("emergency"),
                total=d("total"),
                non_eu=d("non_eu"),
                unreconciled=d("unreconciled"),
            )
        )

    def drivers(a, z):
        """Members whose reporting inconsistency moved by at least half the stable threshold between two months."""
        if a["unreconciled"] is None or z["unreconciled"] is None:
            return []
        d = [
            (member_name(m), mb(z["by_member"][m] - a["by_member"][m])) for m in members
        ]
        return sorted(
            [x for x in d if abs(x[1]) >= stable / 2], key=lambda x: -abs(x[1])
        )[:3]

    def incomplete(period):
        """Why a month is not aligned: each component missing it and its missing members."""
        out = []
        for c in components:
            gap = next(
                (
                    g
                    for g in c.get("gaps", []) + c.get("pending", [])
                    if g["period"] == period
                ),
                None,
            )
            if gap:
                out.append(
                    f"{c['label'].lower()} lacks {', '.join(gap['missing_names'])}"
                )
            elif c["available"] and period not in totals[c["stk_flow"]]:
                out.append(f"{c['label'].lower()} has no {label(period)}")
        return f"{label(period)} is not complete ({'; '.join(out) or 'outside the stored history'})"

    history = [r for r in recs.values() if r["unreconciled"] is not None]
    exact = [r for r in history if abs(r["unreconciled"]) < 0.5]

    # Interpretation: same latest month for both components, previous month complete, not stale.
    com, eme = by_role["commercial"], by_role["emergency"]
    interpretations = []
    if not com["available"] or not eme["available"]:
        missing = [c["label"] for c in (com, eme) if not c["available"]]
        interpretations.append(
            withheld(
                "monthly",
                f"{' and '.join(missing)} not available, so no reading is made",
            )
        )
    else:
        lc, le = com["latest"]["period"], eme["latest"]["period"]
        if lc != le:
            interpretations.append(
                withheld(
                    "monthly",
                    f"components are not aligned: commercial through {label(lc)}, "
                    f"EU emergency through {label(le)}",
                )
            )
        elif com["stale"] or eme["stale"]:
            interpretations.append(
                withheld(
                    "monthly",
                    f"latest complete month {label(lc)} is {com['age_months']} months old "
                    f"(more than {b['stale_after_months']}); no reading on stale data",
                )
            )
        else:
            last = changes[-1] if changes and changes[-1]["period"] == lc else None
            if last is None:
                interpretations.append(
                    withheld("monthly", incomplete(add_months(lc, -1)))
                )
            else:
                interpretations.append(
                    reading(
                        "monthly",
                        last["commercial"],
                        last["emergency"],
                        last["unreconciled"],
                        stable,
                        last["previous"],
                        lc,
                        drivers(recs[last["previous"]], recs[lc]),
                    )
                )
            dec = f"{int(lc[:4]) - 1}-12"
            if lc[5:] == "01":
                pass  # year to date equals the monthly change in January
            elif dec not in recs:
                interpretations.append(
                    withheld("ytd", f"no year-to-date reading: {incomplete(dec)}")
                )
            else:
                a, z = recs[dec], recs[lc]
                u = (
                    None
                    if a["unreconciled"] is None or z["unreconciled"] is None
                    else mb(z["unreconciled"] - a["unreconciled"])
                )
                interpretations.append(
                    reading(
                        "ytd",
                        mb(z["commercial"] - a["commercial"]),
                        mb(z["emergency"] - a["emergency"]),
                        u,
                        stable,
                        dec,
                        lc,
                        drivers(a, z),
                    )
                )

    latest_recon = recs[aligned[-1]] if aligned else None
    return dict(
        title="EU-27 crude oil: commercial vs EU emergency stocks",
        frequency="monthly",
        unit="mb",
        dataset=eu["dataset"],
        product=eu["product"],
        source_url=SOURCE_URL,
        dataset_updated_at=max(
            (d["updated"] for d in stored if d.get("updated")), default=None
        ),
        retrieved_at=max(
            (d["retrieved_at"] for d in stored if d.get("retrieved_at")), default=None
        ),
        barrels_per_tonne=factor,
        factor_source=eu["factor_source"],
        window=b["window"],
        stable_mb=stable,
        stale_after_months=b["stale_after_months"],
        components=components,
        changes=changes[-b["change_months"] :],
        reconciliation=dict(
            latest=recon_mb(latest_recon),
            months_checked=len(history),
            months_exact=len(exact),
            first_period=history[0]["period"] if history else None,
            largest_unreconciled_mb=max(
                (abs(mb(r["unreconciled"])) for r in history), default=None
            ),
        ),
        interpretations=interpretations,
    )
