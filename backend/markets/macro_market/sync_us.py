"""Collect reviewed U.S. macro series from their publishers."""

import argparse
from datetime import datetime
from hashlib import sha256
import json

from backend.common import app_settings
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from backend.collectors.official_macro import sync as official
from backend.common.common import ROOT, atomic_write_json, load_json, utc_now
from backend.storage.path_io import atomic_write_csv, read_csv_if_exists
from backend.common.data_providers import enabled
from backend.common.file_lock import locked
from backend.common.http import get, request as http_request
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture
from backend.markets.macro_market import us_data as data
from backend.storage import for_root

PROVIDERS = {
    data.BOARD: "fed",
    data.TREASURY: "us_treasury",
    data.NY_FED: "nyfed",
    data.BLS: "bls",
    data.BEA: "bea",
    data.CENSUS: "census",
    data.DOL: "dol",
}
PARSERS = {
    "fomc": data.parse_fomc,
    "sofr": data.parse_sofr,
    "reverse_repo": data.parse_repo,
    "empire": data.parse_empire,
}


def official_release(root, release, wanted, today, request):
    source, code = data.OFFICIAL[release]
    provider = PROVIDERS[source]
    field = f"{provider.upper()}_API_KEY"
    key = app_settings.get(field, root)
    if source == data.BEA:
        frames, receipts = official.collect_bea(root, code, key, request=request)
    else:
        if source == data.BLS:
            frame, receipts = official.collect_bls(
                root, code, today, key, request=request, post=http_request
            )
        elif source == data.CENSUS:
            frame, receipts = official.collect_census(
                root, code, today, key, request=request
            )
        else:
            frame, receipts = official.collect_claims(root, today)
        frames = {code: frame}
    return {
        key: dict(
            zip(
                frames[cfg["series_id"]]["observation_date"],
                frames[cfg["series_id"]][cfg["series_id"]],
                strict=True,
            )
        )
        for key, cfg in wanted.items()
    }, receipts


def fetch_release(root, release, wanted, today, request):
    if release in data.OFFICIAL:
        return official_release(root, release, wanted, today, request)
    source, url = data.RELEASES[release]
    provider = PROVIDERS[source]
    receipts = []

    def fetch(url, params=None):
        response = request(url, params=params, timeout=90, provider=provider)
        content = response.content
        receipts.append(capture(root, provider, release, content, response.url))
        return content

    if source == data.TREASURY:
        points = data.parse_treasury(fetch(url), release)
        for year in range(2025, today.year + 1):
            series = (
                "daily_treasury_yield_curve"
                if release == "nominal"
                else "daily_treasury_real_yield_curve"
            )
            endpoint = f"{data.UST}/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all"
            current = data.parse_treasury(
                fetch(
                    endpoint,
                    {
                        "type": series,
                        "field_tdr_date_value": year,
                        "_format": "csv",
                    },
                ),
                release,
            )
            for key, values in current.items():
                if any(not day.startswith(f"{year}-") for day in values):
                    raise ValueError(f"Treasury returned dates outside {year}")
                points[key].update(values)
    elif release in data.SDMX:
        response = request(url, timeout=90, provider=provider)
        native = {}
        points = data.parse_board(response.content, wanted, evidence=native)
        # Some release archives include unreviewed third-party series, such
        # as discontinued Moody's yields in H.15. Retain the reviewed XML
        # elements and the checksum of the source archive.
        evidence = json.dumps(
            {
                "archive_sha256": sha256(response.content).hexdigest(),
                "series_xml": native,
            },
            sort_keys=True,
        ).encode()
        receipts.append(capture(root, provider, release, evidence, response.url))
    elif release == "fomc":
        points = data.parse_fomc(fetch(url), today)
    else:
        params = {
            "sofr": {"startDate": "2018-04-03", "endDate": str(today)},
            "reverse_repo": {
                "startDate": "2013-09-20",
                "endDate": str(today),
                "operationTypes": "Reverse Repo",
                "term": "overnight",
                "securityType": "tsy",
            },
        }.get(release)
        points = PARSERS[release](fetch(url, params))
    return points, receipts


def inputs(root, cfg):
    board, treasury = {}, {}
    h15 = {code: key for key, code in data.H15_CURVE.items()}
    for name, spec in cfg.items():
        release, key = spec["publisher"]["release"], spec["publisher"]["key"]
        code = spec["series_id"]
        if release in data.TREASURY_FIELDS:
            series, dates = f"{release}_{data.TREASURY_FIELDS[release][key]}", treasury
        elif release == "h15" and code in h15:
            series, dates = h15[code], board
        else:
            continue
        frame = read_csv_if_exists(
            data.clean_path(root, name, spec), dtype={"observation_date": str}
        )
        dates[series] = {
            day: None if pd.isna(value) else value
            for day, value in zip(frame["observation_date"], frame[code])
        }
    # The switch applies to the whole curve on a given day. Never fill a
    # missing quote in one leg from a different source.
    return {
        key: {
            **{
                day: v
                for day, v in board[key].items()
                if day < data.TREASURY_SPREAD_START
            },
            **{
                day: v for day, v in quotes.items() if day >= data.TREASURY_SPREAD_START
            },
        }
        for key, quotes in treasury.items()
    }


def publish(root, name, cfg, points, today, seen):
    """Retain the current value's first capture time across unchanged refreshes."""
    if cfg["frequency"] == "daily":
        points = {day: value for day, value in points.items() if day <= str(today)}
    usable = [day for day, value in points.items() if value is not None]
    if not usable:
        raise ValueError(f"No numeric observations for {name}")
    path = data.clean_path(root, name, cfg)
    code = cfg["series_id"]
    old = read_csv_if_exists(
        path, dtype={"observation_date": str, "first_seen_at": str}
    )
    if not old.empty:
        prior = old.set_index("observation_date")
        # Full publisher releases should not silently truncate retained history.
        if not prior.index.isin(points).all():
            raise ValueError(f"Publisher snapshot lost retained periods for {name}")
        prior_values = prior[code].to_dict()
        prior_seen = prior["first_seen_at"].to_dict()
    else:
        prior_values, prior_seen = {}, {}
    rows = []
    for day, value in sorted(points.items()):
        before = prior_values.get(day)
        equal = before == value or (pd.isna(before) and value is None)
        rows.append((day, value, prior_seen.get(day, seen) if equal else seen))
    frame = pd.DataFrame(rows, columns=["observation_date", code, "first_seen_at"])
    atomic_write_csv(frame, path)
    return min(usable), max(usable)


def sync(root=ROOT, releases=None, *, request=get, now=None):
    today = (
        (now or datetime.now(ZoneInfo("America/New_York")))
        .astimezone(ZoneInfo("America/New_York"))
        .date()
    )
    root = Path(root)
    config = data.definitions(root)
    storage = for_root(root)
    state_path = root / data.STATE
    failures = []
    with locked(root, "us_macro"):
        state = load_json(state_path) if state_path.exists() else {}
        for release, (source, _) in data.RELEASES.items():
            if releases and release not in releases:
                continue
            if release in ("nominal", "real", "derived") and not enabled(
                "us_treasury", root
            ):
                continue
            if source in PROVIDERS and not enabled(PROVIDERS[source], root):
                continue
            selected = {
                name: cfg
                for name, cfg in config.items()
                if cfg["publisher"]["release"] == release
            }
            if not selected:
                continue
            wanted = {cfg["publisher"]["key"]: cfg for cfg in selected.values()}
            old = state.get(release, {})
            try:
                if release == "derived":
                    if any(
                        state.get(key, {}).get("status") != "ok"
                        for key in ("h15", "nominal", "real")
                    ):
                        raise ValueError("Treasury curve inputs unavailable")
                    with storage.read("fundamentals"):
                        basis = inputs(root, config)
                    points = {code: data.derive(code, basis, today) for code in wanted}
                    receipts = list(
                        dict.fromkeys(
                            state["h15"]["receipts"]
                            + state["nominal"]["receipts"]
                            + state["real"]["receipts"]
                        )
                    )
                else:
                    points, receipts = fetch_release(
                        root, release, wanted, today, request
                    )
                # Retain exact input artifacts with the clean series. The catalog
                # tracks revisions to values independently of unchanged source files.
                seen = utc_now()
                files = {}
                # Publish a release in one transaction on the shared store.
                with storage.write("fundamentals"):
                    for name, cfg in selected.items():
                        first, last = publish(
                            root,
                            name,
                            cfg,
                            points[cfg["publisher"]["key"]],
                            today,
                            seen,
                        )
                        files[name] = dict(
                            first_observation=first, latest_observation=last
                        )
                state[release] = dict(
                    status="ok",
                    checked_at=utc_now(),
                    last_success_at=utc_now(),
                    receipts=receipts,
                    series=files,
                )
                print(f"{source} {release}: {len(files)} series", flush=True)
            except Exception as exc:
                detail = redact_sensitive_text(exc)
                state[release] = {
                    **old,
                    "status": "unavailable"
                    if isinstance(exc, official.Unavailable)
                    else "error",
                    "detail": detail,
                    "checked_at": utc_now(),
                }
                if not isinstance(exc, official.Unavailable):
                    failures.append(release)
                print(f"{source} {release}: {detail}", flush=True)
            atomic_write_json(state, state_path)
    unavailable = {
        release: row["detail"]
        for release, row in state.items()
        if row["status"] == "unavailable"
        and enabled(PROVIDERS.get(data.RELEASES[release][0], "us_treasury"), root)
    }
    atomic_write_json(
        dict(
            status="partial" if unavailable else "ok",
            checked_at=utc_now(),
            unavailable=unavailable,
        ),
        root / "state/us_macro_summary.json",
    )
    if failures:
        # Last line of the log: unavailable releases above are not the failure.
        reasons = "; ".join(f"{name}: {state[name]['detail']}" for name in failures)
        print(f"Macro collection failed: {reasons}", flush=True)
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", action="append", choices=data.RELEASES)
    args = parser.parse_args()
    raise SystemExit(bool(sync(releases=args.release)))
