from datetime import date, timedelta
import copy
import json
from math import isfinite
import os
import time
import pandas as pd
from backend.common.app_settings import load_environment

from backend.common.common import DATA, CONFIG, settings, load_json
from backend.storage.path_io import read_csv_if_exists
from backend.common.common import merge_revisions, atomic_write_json
from backend.storage.path_io import atomic_write_csv
from backend.storage.system import append_run_log
from backend.common.common import print_summary, preserve_first_seen, utc_now
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture
from backend.common.paths import ROOT
from backend.collectors.eia.hourly import parse_hour

PAGE_SIZE = 5000


# EIA's gateway answers 504 after ~60 s, and identical queries drift either
# side of that limit for minutes at a time. Back off long enough to outlast a
# slow spell; once a spell outlasts the backoff, later pages fail fast.
GATEWAY_RETRY_DELAYS = (30, 90)
_gateway_exhausted = False


def _get_page(url, params, api_key, timeout):
    global _gateway_exhausted
    delays = () if _gateway_exhausted else GATEWAY_RETRY_DELAYS
    for attempt in range(len(delays) + 1):
        try:
            return get(url, params=params, timeout=timeout)
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (502, 503, 504) and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            if status in (502, 503, 504):
                _gateway_exhausted = True
            message = redact_sensitive_text(exc, [api_key])
            raise RuntimeError(f"EIA request failed: {message}") from None


def _fetch_all_pages(url, params, api_key, timeout):
    """Fetch every EIA page and return one combined, raw-inspectable payload."""
    rows = []
    first_response = None
    first_payload = None
    offset = 0
    expected_total = None

    while True:
        page_params = {**params, "offset": offset, "length": PAGE_SIZE}
        response = _get_page(url, page_params, api_key, timeout)
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"EIA returned invalid JSON: {exc}") from None

        if first_response is None:
            first_response = response
            first_payload = copy.deepcopy(payload)

        page = payload.get("response", {})
        if (
            not isinstance(page, dict)
            or "total" not in page
            or not isinstance(page.get("data"), list)
        ):
            raise RuntimeError("EIA returned an incomplete pagination envelope")
        page_rows = page["data"]
        total = int(page["total"])
        if not isinstance(page_rows, list) or total < 0:
            raise RuntimeError("Malformed EIA pagination response")
        if expected_total is None:
            expected_total = total
        elif total != expected_total:
            raise RuntimeError(
                "EIA result changed during pagination; retry on the next sync"
            )
        rows.extend(page_rows)
        if len(rows) > total:
            raise RuntimeError("EIA returned more observations than its declared total")

        if len(rows) == total:
            break
        if not page_rows:
            raise RuntimeError(
                f"EIA pagination stopped at {len(rows):,} of {total:,} rows"
            )
        offset += len(page_rows)

    first_payload.setdefault("response", {})["data"] = rows
    first_payload["response"]["total"] = str(len(rows))
    return first_response, first_payload


def _friday(value):
    try:
        day = date.fromisoformat(value)
        return value == day.isoformat() and day.weekday() == 4
    except (TypeError, ValueError):
        return False


def sync_eia(name, full=False, config_path=None, validate_frame=None):
    load_environment(ROOT)
    cfg = load_json(config_path or CONFIG / "eia_series.json")[name]
    api_key = os.getenv("EIA_API_KEY")
    if not api_key:
        raise RuntimeError(
            "EIA_API_KEY missing. Copy .env.example to .env and add your free key."
        )

    period_column = cfg.get("observation_column", "period")
    path = DATA / "clean" / "eia" / f"{name}.csv"
    old = read_csv_if_exists(path)
    if not old.empty and "series" in old and set(old["series"]) != {cfg["series_id"]}:
        raise ValueError(f"{name} contains observations for another publisher series")
    params = {
        "api_key": api_key,
        "frequency": cfg.get("frequency", "weekly"),
        "data[0]": "value",
        "sort[0][column]": "period",
        "sort[0][direction]": "asc",
    }
    facets = cfg.get("facets", {"series": cfg["series_id"]})
    params.update({f"facets[{key}][]": value for key, value in facets.items()})

    if not full and not old.empty and period_column in old.columns:
        latest = pd.to_datetime(old[period_column], errors="coerce").max()
        if pd.notna(latest):
            start = latest - timedelta(
                days=int(cfg.get("revision_days", settings()["eia_revision_days"]))
            )
            fmt = "%Y-%m-%dT%H" if cfg.get("frequency") == "hourly" else "%Y-%m-%d"
            params["start"] = start.strftime(fmt)

    route = cfg.get("route", "petroleum/sum/sndw").strip("/")
    url = f"https://api.eia.gov/v2/{route}/data/"
    print(f"EIA {name}: {url}")
    if "start" in params:
        print(f"Revision-window start: {params['start']}")

    r, payload = _fetch_all_pages(
        url,
        params,
        api_key,
        settings()["request_timeout_seconds"],
    )
    capture(DATA.parent, "eia", name, json.dumps(payload, sort_keys=True).encode(), url)
    rows = payload.get("response", {}).get("data", [])
    if not rows:
        raise RuntimeError(f"EIA returned no rows for {name}: {payload}")

    new = pd.DataFrame(rows)
    if "period" not in new.columns:
        raise RuntimeError(
            f"EIA schema changed: no period column. Columns={list(new.columns)}"
        )
    if "value" not in new.columns:
        new["value"] = None
    if validate_frame is not None:
        validate_frame(new, cfg, name)
    if "facets" in cfg:
        for field, expected in facets.items():
            if field not in new or set(new[field]) != {expected}:
                raise RuntimeError(f"EIA returned unexpected {field} for {name}")
        if "value-units" not in new or new["period"].duplicated().any():
            raise RuntimeError(
                f"EIA returned missing units or duplicate hours for {name}"
            )
        if not new["period"].map(parse_hour).notna().all():
            raise RuntimeError(f"EIA returned invalid hourly periods for {name}")
        new["series"] = cfg["series_id"]
        new["series-description"] = cfg["description"]
        new = new.rename(columns={"value-units": "units", "period": period_column})
    if cfg.get("release_schedule") == "eia_wngsr":
        if (
            not {"series", "units"}.issubset(new)
            or new[["series", "units"]].isna().any().any()
            or not new["period"].map(_friday).all()
        ):
            raise RuntimeError(
                f"EIA returned missing identities, units or duplicate weeks for {name}"
            )
    if "series" in new.columns:
        returned_series = set(new["series"].dropna().astype(str))
        if returned_series != {cfg["series_id"]}:
            raise RuntimeError(
                f"EIA returned unexpected series for {name}: {sorted(returned_series)}"
            )
    if cfg.get("expected_unit") and "units" in new.columns:
        returned_units = set(new["units"].dropna().astype(str))
        if returned_units != {cfg["expected_unit"]}:
            raise RuntimeError(
                f"EIA returned unexpected units for {name}: {sorted(returned_units)}"
            )
    if new[period_column].isna().any() or new[period_column].duplicated().any():
        raise RuntimeError(f"EIA returned missing or duplicate periods for {name}")

    raw_values = new["value"]
    numbers = pd.to_numeric(
        raw_values.where(~raw_values.map(lambda value: isinstance(value, bool))),
        errors="coerce",
    )
    reported = numbers.map(isfinite)
    # Only an explicit publisher withdrawal with a verified row identity can
    # retract a value. Null, W (withheld), and malformed values are gaps.
    withdrawn = raw_values.map(
        lambda value: isinstance(value, str) and value.strip().casefold() == "withdrawn"
    )
    if "status" in new:
        withdrawn |= raw_values.isna() & new["status"].eq("withdrawn")
    if withdrawn.any():
        identity = new.get("series", pd.Series(index=new.index, dtype=object))
        unit = new.get("units", pd.Series(index=new.index, dtype=object))
        withdrawn &= identity.eq(cfg["series_id"]) & unit.eq(cfg.get("expected_unit"))
    accepted = reported | withdrawn
    if not accepted.any():
        raise RuntimeError(
            f"EIA returned no numeric values or explicit withdrawals for {name}"
        )
    if not accepted.all():
        print(f"EIA {name}: skipped {int((~accepted).sum())} unavailable values")
    new = new.loc[accepted].assign(value=numbers)
    if withdrawn.any() or "source_status" in old:
        new["source_status"] = withdrawn.map({True: "withdrawn", False: None})
    if cfg.get("release_schedule") == "eia_930" and new["units"].isna().any():
        raise RuntimeError(f"EIA returned a reported value without units for {name}")

    # Keep the clean table intentionally small and stable. Some descriptive
    # facet values (notably the literal string "NA") are interpreted as missing
    # by CSV readers and would otherwise produce false revisions every run.
    clean_columns = [
        period_column,
        "series",
        "series-description",
        "value",
        "units",
        "first_seen_at",
        "revision_first_seen_at",
    ]
    if "source_status" in new:
        clean_columns.append("source_status")
    new = preserve_first_seen(new, old, period_column)
    new = new.reindex(columns=clean_columns)
    if not old.empty:
        old = old.reindex(columns=clean_columns)

    raw_latest = DATA / "raw" / "eia" / f"{name}_latest.json"
    atomic_write_json(
        {
            "fetched_at_utc": utc_now(),
            "request_url": redact_sensitive_text(r.url, [api_key]),
            "response": payload,
        },
        raw_latest,
    )

    merged, added, revised = merge_revisions(old, new, [period_column])
    merged = merged.sort_values(period_column)
    if validate_frame is not None:
        validate_frame(merged, cfg, name)
    atomic_write_csv(merged, path)
    append_run_log(
        "EIA", name, "ok", len(old), len(merged), added, revised, cfg["series_id"]
    )
    print_summary(name, merged, added, revised, period_column)
