"""Deterministic evaluation of the signal registry against one metric snapshot.

``evaluate(cfg, snapshot, previous, evaluated_at)`` is a pure function: the same registry, snapshot, previous states and
evaluation instant always give the same result (tests check the digest). Nothing is fetched, fitted or forecast.

Three-valued logic. A leaf is true, false or unknown (missing or stale value, or a referenced signal that is
unknown). ``all`` is false if any child is false, unknown if any is unknown, else true; ``any`` is true if any child is
true, unknown if any is unknown, else false; ``at_least k`` is true with k true children, false when even the unknown
ones could not reach k; ``none`` is ``not any``.

States, in the order they are decided:

  unknown               activation is unknown, or the inputs are not contemporaneous (alignment)
  invalidated           the signal was active / awaiting confirmation / invalidated, and its invalidation condition holds
  inactive              activation is false
  expired               activation still holds but the signal has been continuously active longer than max_active_days
  pending_confirmation  activation holds; the confirmation condition is false or unknown
  active                activation and confirmation hold (or no confirmation is defined)
"""

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json

from .metrics import CATALOG, STALE_STATUSES
from .registry import CLASSIFICATIONS, order

ENGINE_VERSION = "trading_signals_v1"
EVAL_TIME = time(23, 59, 59)
STATES = (
    "active",
    "pending_confirmation",
    "inactive",
    "unknown",
    "invalidated",
    "expired",
)
LIVE = ("active", "pending_confirmation", "invalidated", "expired")


def parse_instant(text):
    if not text:
        return None
    if len(text) == 10:
        return datetime.combine(
            date.fromisoformat(text), datetime.min.time(), timezone.utc
        )
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def eval_instant(day):
    """The daily evaluation: after the CL settlement and the OVX close."""
    return datetime.combine(date.fromisoformat(day), EVAL_TIME, timezone.utc)


def iso(dt):
    return (
        dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def sha(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


class Context:
    def __init__(self, cfg, snapshot, now, results):
        self.cfg, self.metrics, self.now, self.results = (
            cfg,
            snapshot["metrics"],
            now,
            results,
        )

    # Observations ----------------------------------------------------------------------------------------------
    def observe(self, mid, max_age_days=None):
        """(value or None, observation record, reason when unknown)."""
        m = self.metrics.get(mid)
        meta = CATALOG.get(mid, {})
        if m is None:
            return (
                None,
                dict(
                    metric=mid,
                    label=meta.get("label"),
                    unit=meta.get("unit"),
                    cadence=meta.get("cadence"),
                    value=None,
                    status="missing",
                    reason="metric not in snapshot",
                ),
                f"{mid}: not in snapshot",
            )
        record = dict(
            metric=mid,
            label=m["label"],
            unit=m["unit"],
            cadence=m["cadence"],
            value=m["value"],
            period=m["period"],
            available_at=m["available_at"],
            source=m["source"],
            source_status=m["source_status"],
            flags=m["flags"],
            vintage=m.get("vintage"),
            detail=m.get("detail") or {},
        )
        if m["value"] is None:
            return (
                None,
                dict(record, status="missing", reason=m["missing"]),
                f"{mid}: {m['missing']}",
            )
        stale = None
        if m["source_status"] in STALE_STATUSES:
            stale = f"source reports {m['source_status']}"
        elif m["stale_after"] and self.now > parse_instant(m["stale_after"]):
            stale = f"stale after {m['stale_after']}"
        elif (
            max_age_days is not None
            and m["period"]
            and (self.now.date() - date.fromisoformat(m["period"][:10])).days
            > max_age_days
        ):
            stale = f"older than this rule's {max_age_days}-day limit"
        if stale:
            return (
                None,
                dict(record, status="stale", reason=stale),
                f"{mid}: {stale} (period {m['period']})",
            )
        return m["value"], dict(record, status="ok", reason=None), None


def _resolve(value, thresholds, ctx, max_age):
    """(right-hand side, threshold name, extra observation, unknown reason)."""
    if isinstance(value, str) and value.startswith("$"):
        return thresholds[value[1:]], value[1:], None, None
    if isinstance(value, dict):
        v, obs, reason = ctx.observe(value["metric"], max_age)
        if v is None:
            return None, None, obs, reason
        return (
            v * value.get("scale", 1) + value.get("offset", 0),
            f"{value.get('scale', 1)} × {value['metric']}",
            obs,
            None,
        )
    return value, None, None, None


def _compare(op, lhs, rhs):
    if op == "<":
        return lhs < rhs
    if op == "<=":
        return lhs <= rhs
    if op == ">":
        return lhs > rhs
    if op == ">=":
        return lhs >= rhs
    if op == "==":
        return lhs == rhs
    if op == "!=":
        return lhs != rhs
    if op == "in":
        return lhs in rhs
    return lhs not in rhs


def kleene_all(results):
    if any(r is False for r in results):
        return False
    return None if any(r is None for r in results) else True


def kleene_any(results):
    if any(r is True for r in results):
        return True
    return None if any(r is None for r in results) else False


def kleene_at_least(k, results):
    true = sum(1 for r in results if r is True)
    unknown = sum(1 for r in results if r is None)
    if true >= k:
        return True
    return False if true + unknown < k else None


def evaluate_node(node, thresholds, ctx, max_age=None):
    """Evaluated tree: every node carries ``result`` (True / False / None); leaves carry their observation."""
    for kind in ("all", "any", "none"):
        if kind in node:
            children = [evaluate_node(c, thresholds, ctx, max_age) for c in node[kind]]
            rs = [c["result"] for c in children]
            result = (
                kleene_all(rs)
                if kind == "all"
                else kleene_any(rs)
                if kind == "any"
                else (None if kleene_any(rs) is None else not kleene_any(rs))
            )
            return dict(kind=kind, result=result, children=children)
    if "at_least" in node:
        children = [evaluate_node(c, thresholds, ctx, max_age) for c in node["of"]]
        return dict(
            kind="at_least",
            k=node["at_least"],
            n=len(children),
            satisfied=sum(1 for c in children if c["result"] is True),
            result=kleene_at_least(node["at_least"], [c["result"] for c in children]),
            children=children,
        )
    if "not" in node:
        child = evaluate_node(node["not"], thresholds, ctx, max_age)
        return dict(
            kind="not",
            result=None if child["result"] is None else not child["result"],
            children=[child],
        )
    if "signal" in node:
        wanted = node.get("states") or ["active"]
        r = ctx.results.get(node["signal"])
        state = r["state"] if r else "unknown"
        result = None if state == "unknown" else state in wanted
        return dict(
            kind="signal",
            signal=node["signal"],
            label=node.get("label") or (r or {}).get("title") or node["signal"],
            wanted=wanted,
            state=state,
            result=result,
            period=(r or {}).get("observed_through"),
            strength=(r or {}).get("strength"),
            confidence=_get_score(r),
            cadences=(r or {}).get("cadences", []),
            groups=(r or {}).get("evidence_groups", []),
            reason=None if result is not None else f"{node['signal']} is unknown",
        )
    lhs, obs, reason = ctx.observe(node["metric"], max_age)
    rhs, name, extra, rhs_reason = _resolve(node["value"], thresholds, ctx, max_age)
    leaf = dict(
        kind="metric",
        metric=node["metric"],
        label=node.get("label") or obs["label"],
        op=node["op"],
        threshold=rhs,
        threshold_name=name,
        observation=obs,
        compared_with=extra,
    )
    if lhs is None or (rhs is None and node["value"] is not None):
        return dict(leaf, result=None, reason=reason or rhs_reason)
    if node.get("transform") == "abs":
        lhs = abs(lhs)
    return dict(leaf, result=bool(_compare(node["op"], lhs, rhs)), reason=None)


def _get_score(r):
    return ((r or {}).get("confidence") or {}).get("score")


def leaves(tree):
    if tree is None:
        return
    if tree["kind"] in ("metric", "signal"):
        yield tree
        return
    for c in tree.get("children", []):
        yield from leaves(c)


def unmet(tree, path=()):
    """Leaves keeping a condition from holding, with the requirement they sit under."""
    if tree is None or tree["result"] is True:
        return []
    if tree["kind"] in ("metric", "signal"):
        return [
            dict(
                label=tree["label"],
                result=tree["result"],
                reason=tree.get("reason"),
                requirement=" › ".join(path) or None,
                metric=tree.get("metric"),
                signal=tree.get("signal"),
                value=(tree.get("observation") or {}).get("value")
                if tree["kind"] == "metric"
                else tree.get("state"),
                threshold=tree.get("threshold"),
                op=tree.get("op"),
            )
        ]
    label = {"all": "all of", "any": "any of", "none": "none of", "not": "not"}.get(
        tree["kind"]
    )
    if tree["kind"] == "at_least":
        label = f"{tree['k']} of {tree['n']} ({tree['satisfied']} met)"
    out = []
    for c in tree.get("children", []):
        out += unmet(c, path + (label,))
    return out


def _strength(spec, tree, thresholds, ctx, max_age):
    if spec:
        v, _, _ = ctx.observe(spec["metric"], max_age)
        thr = (
            thresholds[spec["threshold"][1:]]
            if isinstance(spec["threshold"], str)
            else spec["threshold"]
        )
        if v is None or spec["full"] == thr:
            return None
        return round(min(1.0, max(0.0, (v - thr) / (spec["full"] - thr))), 4)
    parts = [
        l["strength"]
        for l in leaves(tree)
        if l["kind"] == "signal" and l["result"] is True and l["strength"] is not None
    ]
    return round(sum(parts) / len(parts), 4) if parts else None


def _alignment(spec, trees):
    """Observation dates of every resolved input; unknown when they span more than max_gap_days."""
    dates = []
    for tree in trees:
        for l in leaves(tree):
            if (
                l["kind"] == "metric"
                and l["observation"].get("status") == "ok"
                and l["observation"].get("period")
            ):
                dates.append((l["observation"]["period"][:10], l["metric"]))
            elif l["kind"] == "signal" and l["result"] is not None and l.get("period"):
                dates.append((l["period"][:10], l["signal"]))
    if not dates:
        return dict(checked=bool(spec), dates=[], gap_days=None, ok=True)
    first, last = min(dates), max(dates)
    gap = (date.fromisoformat(last[0]) - date.fromisoformat(first[0])).days
    limit = (spec or {}).get("max_gap_days")
    return dict(
        checked=limit is not None,
        earliest=dict(date=first[0], input=first[1]),
        latest=dict(date=last[0], input=last[1]),
        gap_days=gap,
        max_gap_days=limit,
        ok=limit is None or gap <= limit,
    )


def _confidence(s, act, thresholds, ctx, max_age, engine):
    score, notes = 1.0, []
    flags = sorted(
        {
            f
            for l in leaves(act)
            if l["kind"] == "metric" and l["result"] is not None
            for f in l["observation"].get("flags") or []
        }
    )
    for f in flags:
        score -= engine["flag_penalty"]
        notes.append(f"{f} (−{engine['flag_penalty']})")
    for q in s.get("quality", []):
        r = evaluate_node(q["when"], thresholds, ctx, max_age)["result"]
        if r:
            score -= q["penalty"]
            notes.append(f"{q['note']} (−{q['penalty']})")
    comps = [
        l
        for l in leaves(act)
        if l["kind"] == "signal"
        and l["result"] is True
        and l.get("confidence") is not None
    ]
    if comps:
        worst = min(l["confidence"] for l in comps)
        if worst < score:
            notes.append(f"capped by the weakest component ({worst:.2f})")
            score = worst
    score = round(max(0.0, score), 4)
    labels = engine["confidence_labels"]
    label = (
        "high"
        if score >= labels["high"]
        else "medium"
        if score >= labels["medium"]
        else "low"
    )
    return dict(score=score, label=label, notes=notes)


def _observations(trees):
    seen = {}
    for tree in trees:
        for l in leaves(tree):
            if l["kind"] == "metric":
                for obs in (l["observation"], l.get("compared_with")):
                    if obs:
                        seen.setdefault(obs["metric"], obs)
    return [seen[k] for k in sorted(seen)]


def _groups(act, s):
    out = set()
    for l in leaves(act):
        if l["kind"] == "metric":
            out |= set(CATALOG[l["metric"]]["groups"])
        else:
            out |= set(l.get("groups") or [])
    return sorted(out)


def evaluate_signal(s, ctx, prev, engine):
    th = s["thresholds"]
    max_age = (s.get("freshness") or {}).get("max_age_days")
    act = evaluate_node(s["activation"], th, ctx, max_age)
    conf = (
        evaluate_node(s["confirmation"], th, ctx, max_age)
        if s.get("confirmation")
        else None
    )
    inv = (
        evaluate_node(s["invalidation"], th, ctx, max_age)
        if s.get("invalidation")
        else None
    )
    align = _alignment(s.get("alignment"), [act] + ([conf] if conf else []))
    prev_state = (prev or {}).get("state")
    reasons = []
    if act["result"] is None:
        state = "unknown"
        reasons.append(
            "Activation cannot be decided: "
            + "; ".join(
                sorted(
                    {
                        l["reason"]
                        for l in leaves(act)
                        if l["result"] is None and l.get("reason")
                    }
                )
            )
        )
    elif not align["ok"]:
        state = "unknown"
        reasons.append(
            f"Inputs are not contemporaneous: {align['earliest']['input']} {align['earliest']['date']} vs "
            f"{align['latest']['input']} {align['latest']['date']} ({align['gap_days']} days > {align['max_gap_days']})."
        )
    elif prev_state in LIVE and inv and inv["result"] is True:
        state = "invalidated"
        reasons.append("Invalidation condition holds after the signal was live.")
    elif act["result"] is False:
        state = "inactive"
    else:
        since = (
            (prev or {}).get("active_since")
            if prev_state in ("active", "expired")
            else None
        )
        limit = (s.get("expiration") or {}).get("max_active_days")
        if prev_state == "expired" or (
            since and limit and ctx.now - parse_instant(since) > timedelta(days=limit)
        ):
            state = "expired"
            reasons.append(
                f"Active for more than {limit} days without lapsing; re-arms after activation turns false."
            )
        elif conf is not None and conf["result"] is not True:
            state = "pending_confirmation"
        else:
            state = "active"
    if state == "active":
        active_since = (
            (prev or {}).get("active_since") if prev_state == "active" else iso(ctx.now)
        )
    elif state == "expired":
        active_since = (prev or {}).get("active_since")
    else:
        active_since = None
    if state in ("active", "pending_confirmation", "expired"):
        activated_at = (
            (prev or {}).get("activated_at")
            if prev_state in ("active", "pending_confirmation", "expired")
            else iso(ctx.now)
        )
    else:
        activated_at = None
    transition = None
    if (
        prev_state is None
    ):  # first evaluation of this rule: only a held state is an event
        transition = {"active": "triggered", "pending_confirmation": "candidate"}.get(
            state
        )
    elif state != prev_state:
        transition = (
            {("active", "pending_confirmation"): "confirmed"}.get((state, prev_state))
            or {
                "active": "triggered",
                "pending_confirmation": "candidate",
                "invalidated": "invalidated",
                "expired": "expired",
                "unknown": "became_unknown",
            }.get(state)
            or (
                "lapsed"
                if prev_state in ("active", "pending_confirmation", "expired")
                else "resolved"
                if prev_state == "unknown"
                else None
            )
        )
    trees = [act] + [t for t in (conf, inv) if t]
    obs = _observations(trees)
    holding = state in ("active", "pending_confirmation", "expired", "invalidated")
    evidence = {}
    for kind in ("supporting", "contradicting"):
        evidence[kind] = []
        for item in (s.get("evidence") or {}).get(kind, []):
            t = evaluate_node(item["when"], th, ctx, max_age)
            ls = [l for l in leaves(t) if l["kind"] == "metric"]
            cads = sorted(
                {
                    l["observation"].get("cadence")
                    for l in ls
                    if l["observation"].get("cadence")
                }
            )
            own = {
                CATALOG[l["metric"]]["cadence"]
                for l in leaves(act)
                if l["kind"] == "metric"
            }
            evidence[kind].append(
                dict(
                    label=item["label"],
                    result=t["result"],
                    cadences=cads,
                    context=bool(set(cads) - own) if own else False,
                    observations=[l["observation"] for l in ls],
                    tree=t,
                )
            )
    periods = [
        o["period"][:10] for o in obs if o.get("status") == "ok" and o.get("period")
    ]
    periods += [
        l["period"][:10]
        for l in leaves(act)
        if l["kind"] == "signal" and l["result"] is not None and l.get("period")
    ]
    return dict(
        id=s["id"],
        title=s["title"],
        family=s["family"],
        classification=s["classification"],
        usage=s["usage"],
        horizons=s["horizons"],
        research_status=s["research_status"],
        entry_trigger=False,
        state=state,
        previous_state=prev_state,
        transition=transition,
        activated_at=activated_at,
        active_since=active_since,
        strength=_strength(s.get("strength"), act, th, ctx, max_age)
        if holding
        else None,
        confidence=_confidence(s, act, th, ctx, max_age, engine) if holding else None,
        observed_through=max(periods) if periods else None,
        cadences=sorted(
            {o["cadence"] for o in obs if o.get("cadence")}
            | {
                c
                for l in leaves(act)
                if l["kind"] == "signal"
                for c in l.get("cadences") or []
            }
        ),
        evidence_groups=_groups(act, s),
        triggered_by=[
            dict(
                label=l["label"],
                metric=l.get("metric"),
                signal=l.get("signal"),
                op=l.get("op"),
                threshold=l.get("threshold"),
                threshold_name=l.get("threshold_name"),
                value=(l.get("observation") or {}).get("value"),
                period=(l.get("observation") or {}).get("period") or l.get("period"),
            )
            for l in leaves(act)
            if l["result"] is True
        ]
        if act["result"] is True
        else [],
        missing_confirmations=unmet(conf)
        if conf is not None and act["result"] is True
        else [],
        missing_data=[o for o in obs if o["status"] == "missing"],
        stale_data=[o for o in obs if o["status"] == "stale"],
        alignment=align,
        reasons=reasons,
        observations=obs,
        activation=act,
        confirmation=conf,
        invalidation=inv,
        invalidation_checked=prev_state in LIVE,
        supporting=evidence["supporting"],
        contradicting=evidence["contradicting"],
    )


def evaluate(cfg, snapshot, previous=None, evaluated_at=None):
    """Evaluate every signal. ``previous``: {signal id: {state, active_since, activated_at}} from the last stored run."""
    now = evaluated_at or parse_instant(snapshot["captured_at"])
    previous = previous or {}
    results = {}
    ctx = Context(cfg, snapshot, now, results)
    by_id = {s["id"]: s for s in cfg["signals"]}
    for sid in order(cfg):
        results[sid] = evaluate_signal(
            by_id[sid], ctx, previous.get(sid), cfg["engine"]
        )
    ordered = [results[s["id"]] for s in cfg["signals"]]
    return dict(
        engine_version=ENGINE_VERSION,
        evaluated_at=iso(now),
        captured_at=snapshot["captured_at"],
        mode=snapshot["mode"],
        as_of=snapshot.get("as_of"),
        providers=snapshot["providers"],
        results=ordered,
        summary=summarize(cfg, ordered),
        result_digest=sha(ordered),
    )


# Overlap-aware summary ------------------------------------------------------------------------------------------------
def cluster_of(cfg):
    out = {}
    for cid, c in (cfg.get("evidence_clusters") or {}).items():
        for g in c["groups"]:
            out[g] = cid
    return out


def independent(cfg, results):
    """Active signals per classification, counting correlated evidence once.

    Groups map to clusters (config ``evidence_clusters``). Within a classification, signals are taken broadest first
    (more clusters), then by strength, then id. A signal whose clusters are all covered already is listed as
    overlapping the signals that covered them and adds no count."""
    clusters = cluster_of(cfg)
    out = {}
    for cls in CLASSIFICATIONS:
        active = [
            r for r in results if r["state"] == "active" and r["classification"] == cls
        ]
        keyed = [
            (sorted({clusters.get(g, g) for g in r["evidence_groups"]}), r)
            for r in active
        ]
        keyed.sort(key=lambda kr: (-len(kr[0]), -(kr[1]["strength"] or 0), kr[1]["id"]))
        covered, owner, counted, overlapping = set(), {}, [], {}
        for cs, r in keyed:
            if cs and set(cs) <= covered:
                overlapping[r["id"]] = sorted({owner[c] for c in cs})
                continue
            counted.append(
                dict(
                    id=r["id"],
                    clusters=cs,
                    shares_with=sorted({owner[c] for c in cs if c in covered}),
                )
            )
            for c in cs:
                owner.setdefault(c, r["id"])
            covered |= set(cs)
        out[cls] = dict(
            active=len(active),
            independent=len(counted),
            counted=counted,
            overlapping=overlapping,
            clusters=sorted(covered),
        )
    return out


def summarize(cfg, results):
    counts = {state: sum(1 for r in results if r["state"] == state) for state in STATES}
    by_status = {}
    for r in results:
        by_status.setdefault(r["research_status"], 0)
        by_status[r["research_status"]] += 1
    return dict(
        counts=counts,
        research_status=by_status,
        independent=independent(cfg, results),
        note="Counts of independent evidence clusters, not votes or forecasts. No rule is validated as predictive.",
    )
