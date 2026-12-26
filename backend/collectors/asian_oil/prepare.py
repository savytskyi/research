"""Frontend-ready native histories and strict-period derived indicators."""

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
from backend.collectors.official_production.io import (
    atomic_write_bytes,
    atomic_write_json,
    read_bytes,
    read_text,
)
from backend.collectors.asian_oil.sources import SOURCES
from backend.common.paths import ROOT
from backend.collectors.asian_oil.evidence import now, sha
from backend.collectors.asian_oil.validate import validate_payload


def shift(period, months):
    y, m = map(int, period[:7].split("-"))
    n = y * 12 + m - 1 + months
    return f"{n // 12:04d}-{n % 12 + 1:02d}"


def period_shift(period, count, frequency):
    if frequency == "annual":
        return str(int(period) + count)
    if frequency == "weekly":
        return (date.fromisoformat(period) + timedelta(weeks=count)).isoformat()
    return shift(period, count)


def indicators(points, metric, frequency="monthly"):
    values = {p["period"]: p["value"] for p in points}
    result = []
    for p in sorted(points, key=lambda x: x["period"]):
        value = p["value"]
        period = p["period"]
        previous = values.get(period_shift(period, -1, frequency))
        year = values.get(
            period_shift(
                period,
                -{"monthly": 12, "weekly": 52, "annual": 1}[frequency],
                frequency,
            )
        )
        diff = lambda other: (
            value - other if value is not None and other is not None else None
        )
        pct = lambda other: (
            100 * (value - other) / abs(other)
            if value is not None and other not in (None, 0)
            else None
        )

        def average(n):
            window = [values.get(period_shift(period, -i, frequency)) for i in range(n)]
            return sum(window) / n if all(x is not None for x in window) else None

        seasonal = []
        for i in range(1, 6):
            if frequency == "weekly":
                iso = date.fromisoformat(period).isocalendar()
                try:
                    key = date.fromisocalendar(
                        iso.year - i, iso.week, iso.weekday
                    ).isoformat()
                except ValueError:
                    key = None
            elif frequency == "monthly":
                key = shift(period, -12 * i)
            else:
                key = None
            seasonal.append(values.get(key))
        baseline = sum(seasonal) / 5 if all(x is not None for x in seasonal) else None
        result.append(
            {
                **p,
                "mom": diff(previous),
                "yoy": diff(year),
                "mom_pct": pct(previous) if metric != "utilization" else None,
                "yoy_pct": pct(year) if metric != "utilization" else None,
                "utilization_change_pp": diff(previous)
                if metric == "utilization"
                else None,
                "ma3": average(3),
                "ma12": average(12),
                "seasonal_years": sum(x is not None for x in seasonal),
                "seasonal_average": baseline if metric == "stocks" else None,
                "seasonal_deviation": diff(baseline) if metric == "stocks" else None,
            }
        )
    return result


def series_id(row):
    fields = ("source", "country", "product", "metric", "scope", "unit")
    identity = [row[k] for k in fields]
    if row.get("frequency", "monthly") != "monthly":
        identity.append(row["frequency"])
    return hashlib.sha256(
        json.dumps(identity, separators=(",", ":")).encode()
    ).hexdigest()[:32]


def coverage(points, frequency="monthly"):
    first, last = points[0], points[-1]
    if frequency == "weekly":
        expected = (
            date.fromisoformat(last["period"]) - date.fromisoformat(first["period"])
        ).days // 7 + 1
    elif frequency == "annual":
        expected = int(last["period"]) - int(first["period"]) + 1
    else:
        expected = (
            (int(last["period"][:4]) - int(first["period"][:4])) * 12
            + int(last["period"][5:])
            - int(first["period"][5:])
            + 1
        )
    reported = [p for p in points if p["value"] is not None]
    latest = reported[-1] if reported else None
    result = dict(
        first=first["period"],
        last=last["period"],
        observations=len(reported),
        expected_periods=expected,
        missing_periods=expected - len(reported),
        period_unit={"monthly": "months", "weekly": "weeks", "annual": "years"}[
            frequency
        ],
        null_observations=len(points) - len(reported),
        latest_reported_period=latest["period"] if latest else None,
        latest_reported_end=latest["period_end"] if latest else None,
        latest_age_days=(date.today() - date.fromisoformat(latest["period_end"])).days
        if latest
        else None,
    )
    if frequency == "monthly":
        result.update(expected_months=expected, missing_months=expected - len(reported))
    return result


def stale(item):
    age = item["coverage"]["latest_age_days"]
    return (
        age is None
        or age
        > {"weekly": 21, "monthly": 150, "annual": 800}[
            item.get("frequency", "monthly")
        ]
    )


def comparisons(series):
    """Same calendar month, same product/flow; definitions and units stay visible."""
    groups = {}
    for s in series:
        groups.setdefault(
            (s["product"], s["metric"], s.get("frequency", "monthly")), []
        ).append(s)
    result = []
    for (product, metric, frequency), members in sorted(groups.items()):
        if len({s["country"] for s in members}) < 2:
            continue
        common = set.intersection(
            *[
                {p["period"] for p in s["points"] if p["value"] is not None}
                for s in members
            ]
        )
        if not common:
            continue
        period = max(common)
        rows = []
        for s in members:
            p = next(p for p in s["points"] if p["period"] == period)
            rows.append(
                {
                    **{
                        k: s[k]
                        for k in (
                            "id",
                            "country",
                            "source",
                            "scope",
                            "unit",
                            "definition",
                        )
                    },
                    **{k: p[k] for k in ("value", "yoy_pct", "ma3", "ma12")},
                }
            )
        result.append(
            dict(
                product=product,
                metric=metric,
                frequency=frequency,
                period=period,
                complete_region=False,
                rows=rows,
            )
        )
    return result


def prepare(root=ROOT, state=None):
    root = Path(root)
    if state is None:
        p = root / "state/asian_oil.json"
        state = json.loads(read_text(p)) if p.exists() else {"sources": {}}
    series = {}
    combined = []
    problems = []
    failed_sources = set()
    for name, cfg in SOURCES.items():
        item = state.get("sources", {}).get(name, {})
        path = root / f"data/clean/asian_oil/{name}.json"
        if not cfg["enabled"] or not item.get("clean_sha256"):
            continue
        try:
            content = read_bytes(path)
            if sha(content) != item["clean_sha256"]:
                raise ValueError("Snapshot checksum mismatch")
            payload = json.loads(content)
            validate_payload(payload)
        except (OSError, ValueError) as e:
            problems.append(f"{name}: {e}")
            failed_sources.add(cfg["source"])
            continue
        for row in payload["records"]:
            if row.get("period_kind") == "jan_feb_combined":
                combined.append(row)
                continue
            sid = series_id(row)
            if sid not in series:
                series[sid] = {
                    k: row[k]
                    for k in (
                        "source",
                        "country",
                        "product",
                        "metric",
                        "scope",
                        "unit",
                        "title",
                        "definition",
                    )
                }
                series[sid].update(
                    id=sid,
                    points=[],
                    frequency=row.get("frequency", "monthly"),
                    personal_use_only=row.get("personal_use_only", False),
                    source_url=cfg["url"],
                    terms_url=cfg["terms"],
                    poll_status=item.get("status", "unknown"),
                )
            series[sid]["points"].append(row)
    for item in series.values():
        item["points"] = indicators(item["points"], item["metric"], item["frequency"])
        item["coverage"] = coverage(item["points"], item["frequency"])
        item["stale"] = stale(item)
    base = root / "data/clean/asian_oil/prepared"
    # A failed provider must not prevent healthy siblings from publishing. Reuse
    # only checksum-verified objects from that provider's previous publication.
    if failed_sources and (base / "index.json").exists():
        try:
            previous = json.loads(read_text(base / "index.json"))
            for entry in previous["series"]:
                if entry["source"] not in failed_sources:
                    continue
                digest = entry["history_sha256"]
                if len(digest) != 64 or any(
                    c not in "0123456789abcdef" for c in digest
                ):
                    raise ValueError("Invalid fallback digest")
                content = read_bytes(base / f"objects/{digest}.json")
                if sha(content) != digest:
                    raise ValueError("Fallback history checksum mismatch")
                history = json.loads(content)
                if any(
                    history[k] != entry[k]
                    for k in (
                        "id",
                        "source",
                        "country",
                        "product",
                        "metric",
                        "scope",
                        "unit",
                    )
                ):
                    raise ValueError("Fallback history identity mismatch")
                history["poll_status"] = "error"
                history["preparation_failed"] = True
                history["coverage"] = coverage(
                    history["points"], history.get("frequency", "monthly")
                )
                history["stale"] = stale(history)
                series[entry["id"]] = history
            combined.extend(
                r for r in previous["combined_periods"] if r["source"] in failed_sources
            )
        except (OSError, ValueError, KeyError, TypeError) as error:
            problems.append(f"Last published fallback: {error}")
    # Persist full histories as content-addressed objects; compact index loads quickly.
    index = []
    for sid, item in sorted(series.items()):
        content = json.dumps(
            item, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        digest = sha(content)
        target = base / f"objects/{digest}.json"
        if not (
            target.exists() and target.stat().st_size == len(content)
        ):  # content addressed: present means identical
            atomic_write_bytes(target, content)
        index.append(
            {
                **item,
                "points": item["points"][-1:],
                "history_file": f"objects/{digest}.json",
                "history_sha256": digest,
            }
        )
    sources = {
        name: {
            **cfg,
            **{
                k: v
                for k, v in state.get("sources", {}).get(name, {}).items()
                if k not in ("documents", "queue")
            },
        }
        for name, cfg in SOURCES.items()
    }
    for source in sources.values():
        if source["source"] in failed_sources:
            source.update(
                status="error",
                detail="Snapshot preparation failed; verified prior history retained where available",
            )
    payload = dict(
        schema_version=1,
        published_at=now(),
        series=index,
        combined_periods=combined,
        sources=sources,
        preparation_errors=problems,
        comparisons=comparisons(series.values()),
        regional_coverage=dict(
            complete=False,
            countries=sorted({s["country"] for s in series.values()}),
            definition="Observed country histories only. No complete Asia total or combined hub inventory total is calculated.",
        ),
        limitations=[
            "Country observations retain source scopes. India mass, Japan liquid volume and China mass are not summed or converted to barrels.",
            "METI domestic sales are a demand proxy. Fuel-oil total excludes non-fuel petroleum products. PPAC production includes condensate.",
            "NBS January–February combined periods remain separate; no monthly split or YTD subtraction is invented.",
            "Growth of absolute NBS observations is calculated separately from published comparable-enterprise growth.",
            "Rolling averages require every native reporting period. Stock baselines require all five prior matching months or ISO weeks. Weekly year comparisons use 52 weeks.",
            "Refinery utilization is unavailable without a compatible official capacity denominator or directly reported series.",
            "PAJ, Korea, Singapore and Fujairah are disabled pending verified unrestricted reliable unattended access. Previously captured files are retained for audit, excluded from publication.",
        ],
    )
    if problems and not series:
        state["publication"] = {
            "status": "error",
            "errors": problems,
            "checked_at": now(),
        }
        atomic_write_json(state, root / "state/asian_oil.json")
        raise ValueError("; ".join(problems))
    atomic_write_json(payload, base / "index.json")
    state["publication"] = {
        "status": "partial" if problems else "ok",
        "errors": problems,
        "checked_at": now(),
    }
    atomic_write_json(state, root / "state/asian_oil.json")
    return payload
