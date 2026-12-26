"""CFTC managed-money positioning in NYMEX WTI (CL), from the collected disaggregated report.

Input: ``data/clean/cftc/cl_nymex.csv`` (cftc/41_cl_nymex.py; futures-only disaggregated COT, fut_disagg_txt, contracts
of 1,000 bbl, report observation dates). Prices for the divergence check: EIA Cushing WTI spot
(``data/clean/eia/pricing_wti_spot.csv``), the latest daily price on or before the COT observation, within
``max_price_lag_days``. EIA spot is published with a lag and is a spot price, not the futures settlement; that is stated
with every divergence row.

Definitions
  net            = managed money long - managed money short (contracts)
  net % OI       = net / open interest * 100
  weekly change  = this report - previous report (only when the two reports are 7 days apart; otherwise null)
  percentile     = share of reports in the trailing window (by observation date, current included) strictly below the
                   current value plus half of the ties, x 100. A window needs ``min_history`` reports, else null.
  crowding       = net percentile (3y) >= crowded_high -> extended_long; <= crowded_low -> extended_short;
                   >= leaning_high / <= leaning_low -> leaning; otherwise neutral. State ids describe the net LEVEL
                   against history; display words come from the sign of net (a low percentile can still be net long). Short-side and long-side
                   percentiles are reported separately (a high short percentile is short-covering fuel).
  divergence     = sign of the net change against the sign of the price change over 1 and ``divergence_weeks`` weeks.
"""

from datetime import date, timedelta
import math
from pathlib import Path

from backend.common.cot import adjacent, weekly_rows, week
from backend.common.stats import midpoint_percentile

from backend.storage.path_io import data_exists, read_data_rows, read_dataset_csv
from backend.common.common import finite_float


def load_reports(path):
    rows = []
    for r in read_dataset_csv(path, dtype=str, keep_default_na=False).to_dict(
        "records"
    ):
        long_, short = (
            finite_float(r.get("managed_money_long")),
            finite_float(r.get("managed_money_short")),
        )
        oi = finite_float(r.get("open_interest"))
        if long_ is None or short is None:
            continue
        rows.append(
            dict(
                date=r["observation_date"],
                release=r.get("release_date") or None,
                estimated_release_date=r.get("estimated_release_date") or None,
                downloaded_at=r.get("downloaded_at") or None,
                available_date=r.get("available_date") or None,
                revision_first_seen_at=r.get("revision_first_seen_at") or None,
                long=long_,
                short=short,
                net=long_ - short,
                open_interest=oi,
                producer_net=finite_float(r.get("producer_merchant_net")),
                swap_net=finite_float(r.get("swap_dealer_net")),
                market=r.get("market_name"),
            )
        )
    rows.sort(key=lambda r: r["date"])
    return rows


def load_daily(path, column="value", date_column="period"):
    out = []
    for r in read_data_rows(path):
        value = finite_float(r.get(column))
        if value is not None:
            out.append((r[date_column], value))
    out.sort()
    return out


def percentile(values, x):
    return midpoint_percentile(x, values)


def window_percentile(rows, key, years, minimum):
    latest = rows[-1]
    start = (
        date.fromisoformat(latest["date"]) - timedelta(days=round(365.25 * years))
    ).isoformat()
    values = [r[key] for r in rows if r["date"] > start and r[key] is not None]
    if len(values) < minimum:
        return dict(
            years=years,
            value=None,
            n=len(values),
            required=minimum,
            start=None,
            min=None,
            max=None,
        )
    return dict(
        years=years,
        value=percentile(values, latest[key]),
        n=len(values),
        required=minimum,
        start=min(r["date"] for r in rows if r["date"] > start),
        min=min(values),
        max=max(values),
    )


def _change(rows, key, weeks=1):
    if len(rows) <= weeks:
        return None
    a, b = rows[-1 - weeks], rows[-1]
    if not adjacent(a["date"], b["date"], weeks):
        return None
    return b[key] - a[key]


def price_on(daily, day, max_lag):
    """Latest daily price on or before ``day`` within ``max_lag`` days, as (date, value)."""
    lo, hi = 0, len(daily)
    while lo < hi:
        mid = (lo + hi) // 2
        if daily[mid][0] <= day:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        return None
    found = daily[lo - 1]
    if (date.fromisoformat(day) - date.fromisoformat(found[0])).days > max_lag:
        return None
    return found


def _level_words(net):
    """Display words for each crowding state, from the sign of the net position. The state ids stay unchanged:
    'extended_short' is a historically LOW net level, which is still net length when net > 0."""
    if net is not None and net > 0:
        return dict(
            extended_long="Historically high net length",
            extended_short="Historically low net length",
            leaning_long="Above-normal net length",
            leaning_short="Below-normal net length",
            neutral="Normal range",
        )
    if net is not None and net < 0:
        return dict(
            extended_long="Historically small net short",
            extended_short="Historically large net short",
            leaning_long="Smaller-than-normal net short",
            leaning_short="Larger-than-normal net short",
            neutral="Normal range",
        )
    return dict(
        extended_long="Historically high net exposure",
        extended_short="Historically low net exposure",
        leaning_long="Above-normal net exposure",
        leaning_short="Below-normal net exposure",
        neutral="Normal range",
    )


def crowding(net_pct, long_pct, short_pct, cfg, net=None):
    """Extremity of managed-money net length against its own 3-year range. State 'extended_short' means net exposure
    is unusually LOW for this market; it does not mean managed money is net short (the text words it from the sign)."""
    if net_pct is None:
        return dict(state="unknown", text="Not enough history for a 3-year percentile.")
    if net_pct >= cfg["crowded_high"]:
        state = "extended_long"
    elif net_pct <= cfg["crowded_low"]:
        state = "extended_short"
    elif net_pct >= cfg["leaning_high"]:
        state = "leaning_long"
    elif net_pct <= cfg["leaning_low"]:
        state = "leaning_short"
    else:
        state = "neutral"
    words = _level_words(net)
    side = (
        ""
        if net is None
        else f" (net {'long' if net > 0 else 'short' if net < 0 else 'flat'} {net:+,.0f} contracts)"
    )
    parts = [
        f"{words[state]}: managed-money net{side} at the {net_pct:.0f}th 3-year percentile"
    ]
    if short_pct is not None and short_pct >= cfg["crowded_high"]:
        parts.append(
            f"gross shorts at the {short_pct:.0f}th percentile (short-covering fuel on upside surprises)"
        )
    if long_pct is not None and long_pct >= cfg["crowded_high"]:
        parts.append(
            f"gross longs at the {long_pct:.0f}th percentile (liquidation risk on downside surprises)"
        )
    return dict(state=state, text="; ".join(parts) + ".")


def _corr(xs, ys):
    n = len(xs)
    if n < 10:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


def divergence(rows, daily, cfg):
    """Net-position change against the WTI spot change over 1 and N weeks, plus the trailing correlation of weekly changes."""
    lag = cfg["max_price_lag_days"]
    priced = []
    for r in rows:
        found = price_on(daily, r["date"], lag)
        priced.append(
            dict(
                r,
                price=found[1] if found else None,
                price_date=found[0] if found else None,
            )
        )
    out = []
    for weeks in (1, cfg["divergence_weeks"]):
        if len(priced) <= weeks:
            continue
        a, b = priced[-1 - weeks], priced[-1]
        if not adjacent(a["date"], b["date"], weeks):
            out.append(
                dict(
                    weeks=weeks,
                    status="missing_report",
                    text="Missing weekly report: divergence unavailable.",
                )
            )
            continue
        if b["price"] is None or a["price"] is None:
            out.append(
                dict(
                    weeks=weeks,
                    status="no_price",
                    text="No EIA spot price within the lag window.",
                )
            )
            continue
        dnet, dprice = b["net"] - a["net"], b["price"] - a["price"]
        if dnet * dprice < 0:
            kind = (
                "price_up_positioning_down"
                if dprice > 0
                else "price_down_positioning_up"
            )
            text = (
                f"WTI spot {dprice:+.2f} USD/bbl while managed money cut net length by {abs(dnet):,.0f} contracts"
                if dprice > 0
                else f"WTI spot {dprice:+.2f} USD/bbl while managed money added {dnet:,.0f} contracts net"
            )
        else:
            kind = "aligned" if dnet and dprice else "flat"
            text = f"WTI spot {dprice:+.2f} USD/bbl and managed-money net {dnet:+,.0f} contracts move together"
        out.append(
            dict(
                weeks=weeks,
                status=kind,
                net_change=dnet,
                price_change=dprice,
                start=a["date"],
                end=b["date"],
                price_start=a["price"],
                price_end=b["price"],
                price_dates=[a["price_date"], b["price_date"]],
                text=text,
            )
        )
    n = cfg["correlation_weeks"]
    xs, ys = [], []
    for a, b in zip(priced[:-1], priced[1:]):
        if (
            a["price"] is not None
            and b["price"] is not None
            and adjacent(a["date"], b["date"])
            and (week(priced[-1]["date"]) - week(b["date"])).days < 7 * n
        ):
            xs.append(b["net"] - a["net"])
            ys.append(b["price"] - a["price"])
    return dict(
        rows=out,
        correlation=dict(weeks=n, pairs=len(xs), value=_corr(xs, ys)),
        basis="EIA Cushing WTI spot (published with a lag; not the futures settlement) on or before each COT observation",
        history=priced,
    )


def summary(root, cfg, today=None):
    result, _ = summary_with_reports(root, cfg, today)
    return result


def summary_with_reports(root, cfg, today=None):
    """Return the summary and the same report rows for further calculations."""
    cfg_p = cfg["positioning"]
    path = Path(root) / cfg_p["dataset"]
    if not data_exists(path):
        return (
            dict(
                status="unavailable",
                reason=f"{cfg_p['dataset']} not found; run python -m backend.collectors.cftc.cl_nymex",
            ),
            [],
        )
    rows = weekly_rows(load_reports(path), live=True)
    return _summarize(root, cfg, today, rows), rows


def _summarize(root, cfg, today, rows):
    if len(rows) < 2:
        return dict(status="unavailable", reason="fewer than two CFTC reports stored")
    cfg_p = cfg["positioning"]
    latest = rows[-1]
    minimum = cfg_p["min_history"]
    for r in rows:
        r["gross_share"] = (
            (r["long"] + r["short"]) / r["open_interest"] * 100.0
            if r["open_interest"]
            else None
        )
        r["net_pct_oi"] = (
            r["net"] / r["open_interest"] * 100.0 if r["open_interest"] else None
        )
    pct = {
        key: [window_percentile(rows, key, y, minimum) for y in cfg_p["windows_years"]]
        for key in ("net", "long", "short", "net_pct_oi", "gross_share")
    }
    three = {
        key: next((w["value"] for w in pct[key] if w["years"] == 3), None)
        for key in pct
    }
    daily = load_daily(Path(root) / cfg["volatility"]["spot_csv"])
    div = divergence(rows, daily, cfg_p)
    since = (
        date.fromisoformat(latest["date"])
        - timedelta(days=round(365.25 * cfg_p["history_years"]))
    ).isoformat()
    history = [
        dict(
            date=r["date"],
            long=r["long"],
            short=r["short"],
            net=r["net"],
            price=r["price"],
        )
        for r in div.pop("history")
        if r["date"] > since
    ]
    age = (today - date.fromisoformat(latest["date"])).days if today else None
    stale = age is not None and age > 10
    if today and latest["date"] >= "2026-12-08":
        from backend.common.cot import overdue_at

        stale = today > overdue_at(latest["date"]).date()
    return dict(
        status="ok",
        market=latest["market"],
        date=latest["date"],
        release=latest["release"],
        estimated_release_date=latest["estimated_release_date"],
        age_days=age,
        stale=stale,
        unit="contracts (1,000 bbl)",
        long=latest["long"],
        short=latest["short"],
        net=latest["net"],
        open_interest=latest["open_interest"],
        net_pct_oi=latest["net_pct_oi"],
        gross_share_oi=latest["gross_share"],
        long_short_ratio=latest["long"] / latest["short"] if latest["short"] else None,
        changes={
            k: dict(w1=_change(rows, k), w4=_change(rows, k, 4))
            for k in ("long", "short", "net")
        },
        producer_net=latest["producer_net"],
        swap_net=latest["swap_net"],
        percentiles=pct,
        crowding=crowding(
            three["net"], three["long"], three["short"], cfg_p, latest["net"]
        ),
        divergence=div,
        history=history,
        definitions=dict(
            net="managed money long - short",
            percentile="trailing window by observation date, ties count half",
            report="CFTC disaggregated futures-only report (fut_disagg), positions by observation date, subject to the CFTC calendar",
        ),
    )
