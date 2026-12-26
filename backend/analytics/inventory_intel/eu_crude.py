"""EU-27 crude oil inventories: seasonal chart of monthly Eurostat stocks summed over the 27 member states.

Config: config/inventory_intel.json ``eu_crude``.

Source and scope. Eurostat ``nrg_stk_oilm`` (monthly oil stock levels), product O4100_TOT (crude oil), unit THS_T
(thousand tonnes), one closing-stock flow per scope: STKCL_NAT (everything on national territory, every holder) or
STKCL_NAT_OTH (company-held: no government or agency stocks). The Eurostat collector stores one complete snapshot per
member state (data/clean/eurostat/nrg_stk_oilm_<geo>.json) and never the EU aggregates (eurostat/sync.py), so the
EU-27 total is built here from those stored snapshots. Only the needed cells are decoded, by JSON-stat position; the
extract is cached under data/derived/inventory_intel/ and rebuilt whenever a snapshot file changes.

Rules:

- A month is an EU-27 month only when all 27 members report a number for it. A missing member is never a zero:
  Eurostat's own EU27_2020 figure is the plain sum of whoever reported (in January 2013 it leaves out six members), so it
  is not used; in every month where all 27 report it equals this sum. Incomplete months are listed with the missing
  members, and those after the latest complete month are shown as pending rather than drawn.
- Monthly, end-of-month stocks on a month-of-year axis. Nothing is interpolated into weeks or across a gap.
- Tonnes to barrels with one fixed crude factor (``barrels_per_tonne``). It scales every month alike, so the seasonal
  shape, percentiles and the percentage distance from the average do not depend on it; levels in barrels do.
- Seasonal statistics for a window of N years use the N calendar years before the current (latest complete) month's
  year. A month's average and min-max range need at least ``min_year_share`` of those years (4 of 5, 8 of 10, 12 of 15);
  the years used and those missing are listed. The percentile reuses Inventory Intelligence's monthly rule (the same
  month +/- 1 month in each completed prior year, at least 80 % of that sample).
"""

import hashlib
import json
import math
from datetime import date
from pathlib import Path

from backend.markets.energy.countries import country
from backend.collectors.eurostat.adapter import categories
from backend.common.common import atomic_write_json
from .data import CACHE_DIR, Obs
from .seasonal import SeasonalSeries, mean
from backend.common.seasonal_dates import add_months

MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
SOURCE_URL = "https://ec.europa.eu/eurostat/databrowser/view/nrg_stk_oilm/default/table"
SNAPSHOT_DIR = "data/clean/eurostat"
EUROSTAT_ALIASES = {"EL": "GR"}
EXTRACT_VERSION = 1


class InputError(Exception):
    pass


def member_name(geo):
    return country(EUROSTAT_ALIASES.get(geo, geo))["display_name"]


def validate(cfg):
    members = cfg["members"]
    if len(members) != 27 or len(set(members)) != 27:
        raise ValueError(
            "eu_crude: members must list the 27 EU member states exactly once"
        )
    if any(m.startswith(("EU", "EA")) for m in members):
        raise ValueError("eu_crude: members are individual countries, never aggregates")
    factor = cfg["barrels_per_tonne"]
    if not (isinstance(factor, (int, float)) and 6 < factor < 8.5) or not cfg.get(
        "factor_source"
    ):
        raise ValueError(
            "eu_crude: barrels_per_tonne needs a crude factor (6–8.5 bbl/t) and its source"
        )
    if cfg["unit"] != "THS_T":
        raise ValueError(
            "eu_crude: Eurostat stocks are stored in THS_T (thousand tonnes)"
        )
    if not 0 < cfg["min_year_share"] <= 1:
        raise ValueError("eu_crude: min_year_share must be in (0, 1]")
    ids = [s["id"] for s in cfg["scopes"]]
    if len(set(ids)) != len(ids) or len({s["stk_flow"] for s in cfg["scopes"]}) != len(
        ids
    ):
        raise ValueError("eu_crude: each scope is one distinct Eurostat stock flow")


# ---------------------------------------------------------------------------------------------- stored snapshots
def snapshot_path(root, cfg, geo):
    return Path(root) / SNAPSHOT_DIR / f"{cfg['dataset']}_{geo}.json"


def extract(envelope, geo, flows, product, unit):
    """{flow: {YYYY-MM: [value | None, status | None]}} for one member's stored snapshot, decoded by position.

    Cells Eurostat does not publish are absent; a published cell with a status flag but no value keeps value None."""
    if envelope.get("dataset") != "nrg_stk_oilm" or envelope.get("geo") != geo:
        raise InputError(f"{geo}: snapshot is not nrg_stk_oilm for {geo}")
    payload = envelope["payload"]
    if payload.get("class") != "dataset" or payload.get("version") != "2.0":
        raise InputError(f"{geo}: snapshot is not a complete JSON-stat 2.0 dataset")
    dims, sizes = payload["id"], payload["size"]
    if set(dims) != {"freq", "stk_flow", "siec", "unit", "geo", "time"}:
        raise InputError(f"{geo}: unexpected dimensions {dims}")
    axes = {d: categories(payload, d) for d in dims}
    if axes["geo"] != [geo]:
        raise InputError(f"{geo}: snapshot holds {axes['geo']}")
    strides, step = {}, 1
    for d, size in reversed(list(zip(dims, sizes))):
        strides[d] = step
        step *= size
    fixed = dict(freq="M", siec=product, unit=unit, geo=geo)
    out = {f: {} for f in flows}
    if any(v not in axes[d] for d, v in fixed.items()):
        return out
    base = sum(axes[d].index(v) * strides[d] for d, v in fixed.items())
    values, status = payload.get("value", {}), payload.get("status", {})

    def cell(obj, i):
        if isinstance(obj, list):
            return obj[i] if i < len(obj) else None
        return obj.get(str(i))

    for flow in flows:
        if flow not in axes["stk_flow"]:
            continue
        offset = base + axes["stk_flow"].index(flow) * strides["stk_flow"]
        for t, period in enumerate(axes["time"]):
            i = offset + t * strides["time"]
            value, flag = cell(values, i), cell(status, i)
            if value is None and flag is None:
                continue
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise InputError(f"{geo} {flow} {period}: invalid value {value!r}")
            out[flow][period] = [value, flag]
    return out


def load_members(root, cfg, flows=None, cache_name="eu_crude_members.json"):
    """Every member's crude stocks for the given flows (default: the configured scopes'), from the stored snapshots.

    The extract is cached per caller (cache_name) so endpoints that read different flows do not evict each other."""
    flows = flows or [s["stk_flow"] for s in cfg["scopes"]]
    paths = {m: snapshot_path(root, cfg, m) for m in cfg["members"]}
    stamps = {}
    for m, path in paths.items():
        try:
            st = path.stat()
        except FileNotFoundError:
            stamps[m] = None
            continue
        stamps[m] = [st.st_size, st.st_mtime_ns]
    key = hashlib.sha256(
        json.dumps(
            [EXTRACT_VERSION, flows, cfg["product"], cfg["unit"], stamps],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    cache = Path(root) / CACHE_DIR / cache_name
    try:
        cached = json.loads(cache.read_text())
        if cached.get("key") == key:
            return cached["members"]
    except (OSError, ValueError):
        pass
    members = {}
    for m, path in paths.items():
        if stamps[m] is None:
            members[m] = dict(available=False, reason=f"no stored snapshot {path.name}")
            continue
        envelope = json.loads(path.read_bytes())
        members[m] = dict(
            available=True,
            flows=extract(envelope, m, flows, cfg["product"], cfg["unit"]),
            updated=envelope["payload"].get("updated"),
            retrieved_at=envelope.get("retrieved_at"),
        )
    try:
        atomic_write_json(dict(key=key, members=members), cache)
    except OSError:
        pass  # the cache is an optimization only
    return members


# ------------------------------------------------------------------------------------------------- aggregation
def aggregate(by_member, members):
    """{geo: {period: kt | None}} -> (complete, incomplete).

    complete: [(period, kt)] for months every member reports a number, the sum over all members.
    incomplete: [{period, reported, missing}] for months at least one member reports but not all. A member without a
    number for a month is missing, never zero."""
    periods = sorted(
        {p for m in members for p, v in by_member.get(m, {}).items() if v is not None}
    )
    complete, incomplete = [], []
    for p in periods:
        missing = [m for m in members if by_member.get(m, {}).get(p) is None]
        if missing:
            incomplete.append(
                dict(period=p, reported=len(members) - len(missing), missing=missing)
            )
        else:
            complete.append((p, sum(by_member[m][p] for m in members)))
    return complete, incomplete


def kt_to_mb(kt, barrels_per_tonne):
    """Thousand tonnes -> million barrels: kt x 1,000 t x bbl/t / 1,000,000."""
    return kt * barrels_per_tonne / 1000


def required_years(window, share):
    return math.ceil(round(share * window, 9))


def window_stats(values, year, window, share):
    """Per month of year: average, min and max over the `window` calendar years before `year`.

    values: {year: {month: mb}}. A month needs at least required_years of them; otherwise its statistics are None."""
    ref = list(range(year - window, year))
    need = required_years(window, share)
    rows = []
    for month in range(1, 13):
        found = {y: values[y][month] for y in ref if month in values.get(y, {})}
        row = dict(
            month=month,
            n=len(found),
            missing_years=[y for y in ref if y not in found],
            average=None,
            min=None,
            max=None,
        )
        if len(found) >= need:
            v = list(found.values())
            row.update(average=mean(v), min=min(v), max=max(v))
        rows.append(row)
    return ref, need, rows


def window_payload(series, values, latest, window, share):
    year, month = int(latest.period[:4]), int(latest.period[5:7])
    ref, need, rows = window_stats(values, year, window, share)
    here = rows[month - 1]
    base = dict(window=window, reference_years=ref, required_years=need, rows=rows)
    if here["average"] is None:
        return dict(
            base,
            available=False,
            reason=f"{here['n']} of the {window} years {ref[0]}–{ref[-1]} have a complete EU-27 {MONTHS[month - 1]}; "
            f"{need} required (complete EU-27 history starts {min(values)})",
        )
    pct = series.seasonal_percentile(
        date.fromisoformat(latest.period), latest.value, window, completed_years=True
    )
    deviation = latest.value - here["average"]
    return dict(
        base,
        available=True,
        latest=dict(
            average=here["average"],
            minimum=here["min"],
            maximum=here["max"],
            n_years=here["n"],
            missing_years=here["missing_years"],
            deviation=deviation,
            deviation_pct=deviation / here["average"] * 100
            if here["average"]
            else None,
            range_position="below"
            if latest.value < here["min"]
            else "above"
            if latest.value > here["max"]
            else "within",
            percentile=pct.get("percentile"),
            percentile_basis=pct.get("basis"),
            percentile_n=pct.get("n"),
            percentile_reason=pct.get("reason"),
        ),
    )


def scope_payload(scope, members_data, cfg):
    members = cfg["members"]
    flow = scope["stk_flow"]
    base = {k: scope[k] for k in ("id", "label", "short", "definition", "stk_flow")}
    absent = [
        m
        for m in members
        if not members_data[m]["available"] or not members_data[m]["flows"].get(flow)
    ]
    if absent:
        return dict(
            base,
            available=False,
            reason=f"no stored {flow} crude stocks for {', '.join(absent)}",
        )
    cells = {m: members_data[m]["flows"][flow] for m in members}
    by_member = {m: {p: v for p, (v, _) in cells[m].items()} for m in members}
    complete, incomplete = aggregate(by_member, members)
    if not complete:
        return dict(
            base, available=False, reason="no month is reported by all 27 member states"
        )
    factor = cfg["barrels_per_tonne"]
    points = [Obs(f"{p}-01", kt_to_mb(kt, factor), None) for p, kt in complete]
    kt_by_period = dict(complete)
    s = SeasonalSeries(points, "monthly")
    i = len(points) - 1
    latest = points[i]
    last = latest.period[:7]
    year = int(last[:4])
    values = {}
    for p in points:
        values.setdefault(int(p.period[:4]), {})[int(p.period[5:7])] = p.value
    years = sorted(values)
    named = lambda r: dict(r, missing_names=[member_name(m) for m in r["missing"]])
    # Months after the latest complete one that some members already report: pending, never drawn.
    pending = [named(r) for r in incomplete if r["period"] > last]
    gaps = [named(r) for r in incomplete if complete[0][0] < r["period"] < last]
    prev = s.previous(i)
    k = s.index.get(date(year - 1, int(last[5:7]), 1))
    # Year to date: since the end of December of the previous year (that month must be a complete EU-27 month).
    d = s.index.get(date(year - 1, 12, 1))
    provisional = [m for m in members if cells[m][last][1] == "p"]
    nxt = pending[0]["period"] if pending else None
    member_rows = []
    for m in members:
        kt = by_member[m][last]
        before = by_member[m].get(add_months(last, -1))
        member_rows.append(
            dict(
                geo=m,
                name=member_name(m),
                kt=kt,
                mb=kt_to_mb(kt, factor),
                change_kt=kt - before if before is not None else None,
                status=cells[m][last][1],
                share=kt / kt_by_period[last] * 100 if kt_by_period[last] else None,
                next_kt=by_member[m].get(nxt) if nxt else None,
            )
        )
    windows = {
        str(w): window_payload(s, values, latest, w, cfg["min_year_share"])
        for w in cfg["windows"]
    }
    return dict(
        base,
        available=True,
        unit="mb",
        history_start=points[0].period[:7],
        years=years,
        missing_years=[y for y in range(years[0], year + 1) if y not in values],
        rows=[
            dict(
                month=mo,
                label=MONTHS[mo - 1],
                values={str(y): values[y][mo] for y in years if mo in values[y]},
            )
            for mo in range(1, 13)
        ],
        windows=windows,
        pending=pending,
        gaps=gaps,
        next_period=nxt,
        latest=dict(
            period=last,
            value=latest.value,
            value_kt=kt_by_period[last],
            provisional=provisional,
            previous_period=points[prev].period[:7] if prev is not None else None,
            change=latest.value - points[prev].value if prev is not None else None,
            change_reason=None
            if prev is not None
            else f"{add_months(last, -1)} is not a complete EU-27 month",
            year_ago_period=points[k].period[:7] if k is not None else None,
            year_change=latest.value - points[k].value if k is not None else None,
            year_change_pct=(latest.value - points[k].value) / points[k].value * 100
            if k is not None and points[k].value
            else None,
            ytd_period=f"{year - 1}-12" if d is not None else None,
            ytd_change=latest.value - points[d].value if d is not None else None,
            ytd_reason=None
            if d is not None
            else f"{year - 1}-12 is not a complete EU-27 month",
        ),
        members=member_rows,
    )


def build(root, cfg):
    eu = cfg["eu_crude"]
    validate(eu)
    members_data = load_members(root, eu)
    stored = [d for d in members_data.values() if d["available"]]
    if not stored:
        raise InputError(
            "no Eurostat nrg_stk_oilm snapshots are stored (python -m backend.collectors.eurostat.sync)"
        )
    return dict(
        title="EU-27 crude oil inventories",
        frequency="monthly",
        unit="mb",
        unit_label="million barrels",
        dataset=eu["dataset"],
        product=eu["product"],
        source_url=SOURCE_URL,
        dataset_updated_at=max(
            (d["updated"] for d in stored if d.get("updated")), default=None
        ),
        retrieved_at=max(
            (d["retrieved_at"] for d in stored if d.get("retrieved_at")), default=None
        ),
        membership=eu["membership"],
        members=[dict(geo=m, name=member_name(m)) for m in eu["members"]],
        barrels_per_tonne=eu["barrels_per_tonne"],
        factor_source=eu["factor_source"],
        factor_url=eu["factor_url"],
        windows=eu["windows"],
        default_window=eu["default_window"],
        min_year_share=eu["min_year_share"],
        scopes=[scope_payload(s, members_data, eu) for s in eu["scopes"]],
    )
