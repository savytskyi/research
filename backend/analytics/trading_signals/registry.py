"""Signal registry: loads config/trading_signals.json and refuses definitions that break the engine's rules.

Checks (each raises RegistryError with the signal id):

* unique ids; required fields; known family, usage, classification, horizons and research status;
* ``entry_trigger`` must be false: no rule opens or closes a trade;
* ``research_status: validated`` needs a ``validation`` record (study reference, sample, date); every rule shipped is
  ``candidate``, and candidates and validated rules are reported separately;
* every metric exists in the catalog (trading_signals.metrics.CATALOG), every ``$threshold`` is defined, numeric
  operators are not applied to label or boolean metrics;
* composite references point to known signals and form no cycle;
* time alignment: activation, confirmation and invalidation may not mix monthly data with daily or weekly data, and
  mixing daily with weekly needs an explicit ``alignment.max_gap_days`` (checked against observation dates at
  evaluation). Supporting and contradicting evidence may use any cadence and is labelled as context.
"""

import hashlib
import json
from pathlib import Path

from .metrics import CATALOG

CONFIG = "config/trading_signals.json"
CLASSIFICATIONS = ("bullish", "bearish", "neutral", "risk")
HORIZONS = ("short", "swing", "long")
NUMERIC_OPS = ("<", "<=", ">", ">=")
OPS = NUMERIC_OPS + ("==", "!=", "in", "not_in")
COMBINATORS = ("all", "any", "at_least", "none", "not")
REQUIRED = (
    "id",
    "family",
    "title",
    "description",
    "rationale",
    "classification",
    "usage",
    "horizons",
    "research_status",
    "entry_trigger",
    "thresholds",
    "activation",
    "data_requirements",
)
SECTIONS = ("activation", "confirmation", "invalidation")


class RegistryError(ValueError):
    pass


def digest(cfg):
    return hashlib.sha256(
        json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def load(root):
    cfg = json.loads((Path(root) / CONFIG).read_text())
    validate(cfg)
    return cfg


def walk(node):
    """Yield every leaf of a condition tree."""
    if node is None:
        return
    for key in ("all", "any", "none"):
        if key in node:
            for child in node[key]:
                yield from walk(child)
            return
    if "at_least" in node:
        for child in node["of"]:
            yield from walk(child)
        return
    if "not" in node:
        yield from walk(node["not"])
        return
    yield node


def _check_tree(sid, node, thresholds, ids, where):
    if not isinstance(node, dict):
        raise RegistryError(f"{sid}: {where} must be an object")
    kinds = [k for k in COMBINATORS if k in node] + [
        k for k in ("metric", "signal") if k in node
    ]
    if len(kinds) != 1:
        raise RegistryError(
            f"{sid}: {where} node needs exactly one of {', '.join(COMBINATORS + ('metric', 'signal'))}"
        )
    kind = kinds[0]
    if kind in ("all", "any", "none"):
        if not node[kind]:
            raise RegistryError(f"{sid}: {where} {kind} is empty")
        for child in node[kind]:
            _check_tree(sid, child, thresholds, ids, where)
    elif kind == "at_least":
        k, of = node["at_least"], node.get("of") or []
        if not isinstance(k, int) or not 1 <= k <= len(of):
            raise RegistryError(f"{sid}: {where} at_least must be 1..{len(of)}")
        for child in of:
            _check_tree(sid, child, thresholds, ids, where)
    elif kind == "not":
        _check_tree(sid, node["not"], thresholds, ids, where)
    elif kind == "signal":
        if node["signal"] not in ids:
            raise RegistryError(
                f"{sid}: {where} references unknown signal {node['signal']}"
            )
    else:
        m = CATALOG.get(node["metric"])
        if not m:
            raise RegistryError(
                f"{sid}: {where} references unknown metric {node['metric']}"
            )
        if node.get("op") not in OPS:
            raise RegistryError(
                f"{sid}: {where} operator {node.get('op')!r} not one of {', '.join(OPS)}"
            )
        if node["op"] in NUMERIC_OPS and m["unit"] in ("label", "bool"):
            raise RegistryError(
                f"{sid}: {where} numeric operator on {m['unit']} metric {node['metric']}"
            )
        value = node.get("value")
        if (
            isinstance(value, str)
            and value.startswith("$")
            and value[1:] not in thresholds
        ):
            raise RegistryError(f"{sid}: {where} threshold {value} is not defined")
        if isinstance(value, dict):
            if value.get("metric") not in CATALOG:
                raise RegistryError(
                    f"{sid}: {where} compares with unknown metric {value.get('metric')}"
                )
        if "value" not in node:
            raise RegistryError(f"{sid}: {where} leaf {node['metric']} has no value")


def cadences(cfg):
    """{signal id: set of cadences of its activation/confirmation/invalidation inputs}, components included."""
    by_id = {s["id"]: s for s in cfg["signals"]}
    out, visiting = {}, set()

    def of(sid):
        if sid in out:
            return out[sid]
        if sid in visiting:
            raise RegistryError(f"{sid}: composite reference cycle")
        visiting.add(sid)
        found = set()
        s = by_id[sid]
        for section in SECTIONS:
            for leaf in walk(s.get(section)):
                if "metric" in leaf:
                    found.add(CATALOG[leaf["metric"]]["cadence"])
                    if isinstance(leaf.get("value"), dict):
                        found.add(CATALOG[leaf["value"]["metric"]]["cadence"])
                else:
                    found |= of(leaf["signal"])
        visiting.discard(sid)
        out[sid] = found
        return found

    for sid in by_id:
        of(sid)
    return out


def order(cfg):
    """Signal ids with every referenced component before the signals using it (stable otherwise)."""
    by_id = {s["id"]: s for s in cfg["signals"]}
    done, out = set(), []

    def visit(sid):
        if sid in done:
            return
        for section in SECTIONS:
            for leaf in walk(by_id[sid].get(section)):
                if "signal" in leaf:
                    visit(leaf["signal"])
        done.add(sid)
        out.append(sid)

    for s in cfg["signals"]:
        visit(s["id"])
    return out


def validate(cfg):
    signals = cfg.get("signals") or []
    ids = [s.get("id") for s in signals]
    if len(set(ids)) != len(ids):
        raise RegistryError("duplicate signal ids")
    families, usages = cfg.get("families", {}), cfg.get("usages", {})
    statuses = cfg.get("engine", {}).get(
        "research_statuses", ("candidate", "validated", "retired")
    )
    for s in signals:
        sid = s.get("id", "?")
        for field in REQUIRED:
            if field not in s:
                raise RegistryError(f"{sid}: missing {field}")
        if s["family"] not in families:
            raise RegistryError(f"{sid}: unknown family {s['family']}")
        if s["usage"] not in usages:
            raise RegistryError(f"{sid}: unknown usage {s['usage']}")
        if s["classification"] not in CLASSIFICATIONS:
            raise RegistryError(
                f"{sid}: classification must be one of {', '.join(CLASSIFICATIONS)}"
            )
        if not s["horizons"] or any(h not in HORIZONS for h in s["horizons"]):
            raise RegistryError(
                f"{sid}: horizons must be a non-empty subset of {', '.join(HORIZONS)}"
            )
        if s["entry_trigger"] is not False:
            raise RegistryError(
                f"{sid}: entry_trigger must be false; no signal opens or closes trades"
            )
        if s["research_status"] not in statuses:
            raise RegistryError(
                f"{sid}: unknown research_status {s['research_status']}"
            )
        if s["research_status"] == "validated":
            v = s.get("validation") or {}
            if not all(v.get(k) for k in ("study", "sample", "validated_on")):
                raise RegistryError(
                    f"{sid}: a validated rule needs validation.study, .sample and .validated_on"
                )
        for section in SECTIONS:
            if s.get(section) is not None:
                _check_tree(sid, s[section], s["thresholds"], ids, section)
        for kind in ("supporting", "contradicting"):
            for item in (s.get("evidence") or {}).get(kind, []):
                _check_tree(sid, item["when"], s["thresholds"], ids, f"evidence.{kind}")
        for q in s.get("quality", []):
            _check_tree(sid, q["when"], s["thresholds"], ids, "quality")
            if not 0 < q.get("penalty", 0) <= 1:
                raise RegistryError(f"{sid}: quality penalty must be within (0, 1]")
        st = s.get("strength")
        if st and (
            st.get("metric") not in CATALOG or "full" not in st or "threshold" not in st
        ):
            raise RegistryError(
                f"{sid}: strength needs a catalog metric, threshold and full"
            )
        exp = s.get("expiration") or {}
        if "max_active_days" in exp and (
            not isinstance(exp["max_active_days"], int) or exp["max_active_days"] < 1
        ):
            raise RegistryError(
                f"{sid}: expiration.max_active_days must be a positive integer"
            )
    found = cadences(cfg)
    for s in signals:
        c = found[s["id"]]
        if "monthly" in c and len(c) > 1:
            raise RegistryError(
                f"{s['id']}: mixes monthly with {', '.join(sorted(c - {'monthly'}))} inputs; lagging monthly data "
                "may only appear as supporting/contradicting context"
            )
        if {"daily", "weekly"} <= c and not (s.get("alignment") or {}).get(
            "max_gap_days"
        ):
            raise RegistryError(
                f"{s['id']}: mixes daily and weekly inputs without alignment.max_gap_days"
            )
    return cfg
