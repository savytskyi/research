"""All-listed and active-market quote coverage of a CL options snapshot.

The snapshot's acceptance rule is unchanged: near-money contracts (``near_money_pct`` of the future) with a bid and an
ask over all near-money contracts with market data, minimum ``min_near_money_quote_share`` (80%). That *all-listed*
share stays the primary, historically comparable number and decides ``ok`` / ``partial`` as before.

Newly listed far weeklies often have no market at all for days (2026-11-13: five weeklies, ~70 near-money contracts
each, no bid, ask, OI, volume or trade on any strike, while every other expiry was 97-100% quoted). They pull the
all-listed share under 80% although nothing in the collection failed. The *active-market* share is computed beside it
for diagnosis, excluding only whole expiry groups that rule ``RULE`` proves inactive. It never changes the run status,
and a stored status is never rewritten.

Rule active-market-v1. An expiry group (expiry date + trading class) of a run is excluded only when all hold:
  1. the run was not interrupted (no lost session, every requested contract attempted) and had no discovery errors;
  2. every contract of the group in the run returned market data (no failed request);
  3. no contract of the group has a bid > 0 or an ask > 0;
  4. open interest was received for every contract and is 0 for all; volume was received for every contract and is 0
     for all; no contract has a last trade price > 0 (missing OI or volume is not zero: the group stays);
  5. no earlier usable run (ok / partial) saw a bid, ask, positive OI, positive volume or a last trade for any contract
     of the group (an expiry that was active and lost its quotes stays in the denominator);
  6. at least one other group of the run has two-sided quotes (an outage that empties every expiry excludes nothing).
"""

from backend.markets.options.store import PUBLISHED_RUN_SQL

RULE = "active-market-v1"


def _share(quoted, total):
    return None if not total else round(quoted / total, 4)


def assess(db, run_id, band, minimum, *, interrupted=False, discovery_errors=()):
    """{'all_listed': {...}, 'active_market': {...}, 'quality': ...} for one run (read-only).

    quality: 'ok' (all-listed share meets the minimum), 'inactive_listings' (it does not, but the active-market share
    does: the shortfall is explained by expiries the rule proves inactive), 'degraded' (the active-market share is also
    below the minimum), or None (no near-money contracts)."""
    rows = db.execute(
        "SELECT c.expiry, c.trading_class, c.id, c.strike, MIN(c.first_seen_at) OVER (PARTITION BY c.expiry, c.trading_class) first_seen, "
        "o.status, o.bid, o.ask, o.last, o.open_interest, COALESCE(o.volume, o.option_volume) volume, o.underlying_price "
        "FROM option_observations o JOIN option_contracts c ON c.id = o.option_contract_id WHERE o.run_id = ?",
        (run_id,),
    ).fetchall()
    groups = {}
    for r in rows:
        groups.setdefault((r[0], r[1]), []).append(r)

    def near(r):
        return (
            r[5] != "failed" and r[11] and r[11] > 0 and abs(r[3] / r[11] - 1.0) <= band
        )

    def quoted(r):
        return r[6] is not None and r[7] is not None

    started = db.execute(
        "SELECT started_at FROM option_snapshot_runs WHERE id = ?", (run_id,)
    ).fetchone()
    started = started[0] if started else None
    candidates = {}
    if not interrupted and not discovery_errors:
        for key, members in groups.items():
            if any(r[5] == "failed" for r in members):
                continue
            if any((r[6] or 0) > 0 or (r[7] or 0) > 0 for r in members):
                continue
            if any(
                r[9] is None
                or r[9] != 0
                or r[10] is None
                or r[10] != 0
                or (r[8] or 0) > 0
                for r in members
            ):
                continue
            candidates[key] = members
    # 6: some other group must be quoted, else this looks like a market-data outage.
    if candidates and not any(
        quoted(r)
        for key, members in groups.items()
        if key not in candidates
        for r in members
    ):
        candidates = {}
    excluded = []
    for (expiry, trading_class), members in sorted(candidates.items()):
        ids = [r[2] for r in members]
        marks = ",".join("?" * len(ids))
        earlier = db.execute(
            f"SELECT 1 FROM option_observations o JOIN option_snapshot_runs r ON r.id = o.run_id AND {PUBLISHED_RUN_SQL} "
            f"WHERE o.option_contract_id IN ({marks}) AND o.run_id != ? AND r.status IN ('ok', 'partial') "
            f"AND (? IS NULL OR r.started_at < ?) AND (o.bid > 0 OR o.ask > 0 OR o.open_interest > 0 "
            f"OR COALESCE(o.volume, o.option_volume) > 0 OR o.last > 0) LIMIT 1",
            (*ids, run_id, started, started),
        ).fetchone()
        if earlier:
            continue  # was active before: losing its quotes is not inactivity
        excluded.append(
            dict(
                expiry=expiry,
                trading_class=trading_class,
                contracts=len(members),
                near_money_contracts=sum(1 for r in members if near(r)),
                first_seen=(members[0][4] or "")[:10],
                reasons=[
                    "every contract returned market data",
                    "no bid or ask on any strike",
                    "open interest 0 and volume 0 received for every contract, no last trade",
                    "never active in an earlier usable snapshot",
                ],
            )
        )
    skip = {(e["expiry"], e["trading_class"]) for e in excluded}
    near_all = [r for r in rows if near(r)]
    near_active = [r for r in near_all if (r[0], r[1]) not in skip]
    all_quoted = sum(quoted(r) for r in near_all)
    active_quoted = sum(quoted(r) for r in near_active)
    all_share, active_share = (
        _share(all_quoted, len(near_all)),
        _share(active_quoted, len(near_active)),
    )
    if all_share is None:
        quality = None
    elif all_share >= minimum:
        quality = "ok"
    elif excluded and active_share is not None and active_share >= minimum:
        quality = "inactive_listings"
    else:
        quality = "degraded"
    return dict(
        rule=RULE,
        minimum=minimum,
        quality=quality,
        all_listed=dict(
            quotes=all_quoted,
            contracts=len(near_all),
            share=all_share,
            meets_minimum=all_share is not None and all_share >= minimum,
        ),
        active_market=dict(
            quotes=active_quoted,
            contracts=len(near_active),
            share=active_share,
            meets_minimum=active_share is not None and active_share >= minimum,
            excluded=excluded,
        ),
    )
