"""Energy catalog reads for the web server: one persistent worker, JSON lines over stdin/stdout.

frontend/server/energy/energyDb.ts starts ``python -m backend.orchestration.energy_serve <root>`` once and sends requests ``{"id", "op", "args"}``;
each answer is one line ``{"id", "ok": true, "result"}`` or ``{"id", "ok": false, "error", "kind"}`` (kind: not_found,
not_published, invalid, integrity, busy, error). This replaces a Python spawn per request (interpreter start, imports and a
fresh database open: ~0.3-0.5 s each) with one process that keeps its imports and the storage layer's read view.

It is not a database server: it holds no lock between requests (storage reads release their read view after a few
idle seconds or as soon as a writer waits), answers one request at a time, and every request reads one published
generation (energy/catalog.py), so an answer never mixes two publications. Answers that depend only on a generation
are cached as serialized JSON per generation, within SR_ENERGY_SERVE_CACHE_MB; a new publication is seen on the next
request. The full catalog is streamed (never held in memory) and is cached by the web server, per generation.
"""

from collections import OrderedDict
from datetime import datetime

from backend.markets.energy import eia930, gas_monthly
import json
import os
import signal
import sys
import time
from pathlib import Path

import duckdb

from backend.markets.energy.catalog import (
    Catalog,
    IntegrityError,
    NotPublished,
    SeriesNotFound,
    _dump,
)
from backend.analytics.assessment.api import Invalid as AssessmentInvalid, Unpublished
from backend.common.paths import ROOT
from backend.common.process_group import exit_on_term
from backend.storage import LockTimeout
from backend.common.redaction import redact_sensitive_text

CACHE_BYTES = int(float(os.environ.get("SR_ENERGY_SERVE_CACHE_MB", "256")) * 2**20)
SLOW_MS = int(os.environ.get("SR_ENERGY_SERVE_SLOW_MS", "1000"))
ID = set("0123456789abcdef")


class Invalid(ValueError):
    pass


class Raw(str):
    """An answer already serialized as JSON."""


class Stream:
    """An answer written as JSON text pieces."""

    def __init__(self, parts):
        self.parts = parts


def _series_id(value):
    if not isinstance(value, str) or len(value) != 32 or not set(value) <= ID:
        raise SeriesNotFound("Energy series not found")
    return value


def _provider_codes(source, codes, limit=64):
    if (
        not isinstance(source, str)
        or not source
        or len(source) > 80
        or not isinstance(codes, list)
        or not 1 <= len(codes) <= limit
    ):
        raise Invalid("Invalid provider series selection")
    if any(not isinstance(code, str) or not code or len(code) > 80 for code in codes):
        raise Invalid("Invalid provider series codes")
    return tuple(sorted(set(codes)))


def _country(value):
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 2
        or not value.isalpha()
        or not value.isupper()
    ):
        raise Invalid("Invalid country")
    return value


class Worker:
    def __init__(self, root):
        self.catalog = Catalog(root)
        self.root = self.catalog.root
        self.views = OrderedDict()  # generation -> View (runs/flags cached inside)
        self.cache = OrderedDict()  # (generation, op, args) -> Raw JSON
        self.cache_bytes = 0

    def view(self, generation=None):
        generation = generation if generation is not None else self.catalog.latest()
        if generation is None:
            raise NotPublished("energy catalog not published yet")
        if generation not in self.views:
            with self.catalog.at(generation) as view:
                self.views[generation] = view
            while len(self.views) > 2:
                old, _ = self.views.popitem(last=False)
                for key in [k for k in self.cache if k[0] == old]:
                    self.cache_bytes -= len(self.cache.pop(key))
        return self.views[generation]

    def cached(self, view, key, compute):
        """Raw JSON of ``compute()`` (a value, or JSON text), cached per generation within CACHE_BYTES."""
        key = (view.generation, *key)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        try:
            value = compute()
        except duckdb.OutOfMemoryException:
            # An idle DuckDB reader can retain enough index memory to exhaust
            # even a bounded scan. Retry once on the same published generation.
            view.db.storage.database(view.db.name).release()
            value = compute()
        text = Raw(value if isinstance(value, str) else _dump(value))
        if len(text) <= CACHE_BYTES // 4:
            self.cache[key] = text
            self.cache_bytes += len(text)
            while self.cache_bytes > CACHE_BYTES and self.cache:
                self.cache_bytes -= len(self.cache.popitem(last=False)[1])
        return text

    # -- operations ------------------------------------------------------------------------------------------
    def op_generation(self, args):
        view = self.view()
        return dict(generation=view.generation, published_at=view.published_at)

    def op_chart_search(self, args):
        terms, limit = args.get("terms"), args.get("limit")
        if (
            not isinstance(terms, list)
            or not 1 <= len(terms) <= 32
            or any(
                not isinstance(term, str) or not 1 <= len(term) <= 200 for term in terms
            )
            or type(limit) is not int
            or not 1 <= limit <= 100
        ):
            raise Invalid("Invalid chart catalog search")
        return self.catalog.search_charts(terms, limit)

    def op_catalog(self, args):
        return Stream(self.view(args.get("generation")).document_parts(public=True))

    def op_view(self, args):
        view = self.view()
        name, country = args.get("view"), _country(args.get("country"))
        if not isinstance(name, str):
            raise Invalid("Invalid view")
        return self.cached(
            view,
            ("view", name, country),
            lambda: view.prepared_view_text(name, country),
        )

    def op_provider_series(self, args):
        source = args.get("source")
        codes = _provider_codes(source, args.get("codes"))
        view = self.view(args.get("generation"))
        return self.cached(
            view,
            ("provider_series", source, codes),
            lambda: view.provider_series(source, list(codes)),
        )

    def op_provider_catalog(self, args):
        providers = args.get("providers")
        if not isinstance(providers, dict) or not 1 <= len(providers) <= 16:
            raise Invalid("Invalid provider catalog selection")
        selections = tuple(
            (source, _provider_codes(source, codes, 512))
            for source, codes in providers.items()
        )
        if sum(len(codes) for _, codes in selections) > 512:
            raise Invalid("Too many provider series codes")
        view = self.view(args.get("generation"))
        return self.cached(
            view,
            ("provider_catalog", selections),
            lambda: view.provider_catalog(selections),
        )

    def op_comparison(self, args):
        view = self.view()
        sid = _series_id(args.get("id"))
        return self.cached(view, ("comparison", sid), lambda: view.comparison(sid))

    def op_history(self, args):
        view = self.view(args.get("generation"))
        payload, item = view.history(
            _series_id(args.get("id")), include_fred_archive=False
        )
        if args.get("compact"):
            payload["points"] = [
                dict(date=p["date"], value=p["value"]) for p in payload["points"]
            ]
        from backend.common.release_schedule import (
            release_status,
            schedule_for_energy_source,
        )

        schedule = schedule_for_energy_source(
            item.get("source"), item.get("frequency"), item.get("source_series_id")
        )
        latest = (item.get("summary") or {}).get("latest_date")
        if schedule in ("fred_h15", "fred_sp500") and latest:
            status = release_status(schedule, latest)
            item = dict(
                item,
                next_release_expected_at=status["expected_at"],
                next_release_overdue_at=status["overdue_at"],
            )
        return dict(payload=payload, item=item)

    def op_macro_market_returns(self, args):
        from backend.markets.macro_market.cross_asset import FX, SPOT, market_returns

        instrument, generation = args.get("instrument"), args.get("generation")
        if not isinstance(instrument, str) or (
            instrument not in FX and instrument not in SPOT
        ):
            raise Invalid("Choose an Energy-backed instrument")
        if generation is not None and (type(generation) is not int or generation < 1):
            raise Invalid("Invalid Energy generation")
        return market_returns(self.root, instrument, generation=generation)

    def op_macro_vintages(self, args):
        from backend.markets.macro_market.vintages import read

        view = self.view(args.get("generation"))
        item = view.item(_series_id(args.get("id")))
        return dict(item=item, archive=read(view, item, args["mode"], args.get("day")))

    def op_trade(self, args):
        view = self.view()
        country, period = _country(args.get("country")), args.get("period")
        if country is None:
            raise Invalid("Invalid country")
        where = "d.source = 'UN Comtrade' AND d.country = ? AND d.scope <> 'national'"
        if not period:
            return self.cached(
                view,
                ("trade", country),
                lambda: "[" + ",".join(view.browser_texts(where, [country])) + "]",
            )
        if not isinstance(period, str) or len(period) != 10:
            raise Invalid("Invalid trade period")

        def rows():
            points = view.trade_points(country, period)
            return [
                dict(
                    row, trade_points=[points[row["id"]]] if row["id"] in points else []
                )
                for row in view.browser_rows(where, [country])
            ]

        return self.cached(view, ("trade", country, period), rows)

    def op_overview_index(self, args):
        view = self.view()
        from backend.markets.energy.countries import countries

        return self.cached(
            view,
            ("overview_index",),
            lambda: dict(
                groups=view.overview_groups(),
                countries=countries(),
                sync_runs=view.runs(),
                published_at=view.published_at,
            ),
        )

    def op_overview_rows(self, args):
        view = self.view()
        key, period = args.get("key"), args.get("period")
        if (
            not isinstance(key, str)
            or len(key) != 32
            or not set(key) <= ID
            or not isinstance(period, str)
        ):
            raise Invalid("Invalid overview selection")
        cohort = json.loads(
            self.cached(
                view, ("overview_cohort", key), lambda: view.overview_cohort(key)
            )
        )
        return dict(
            period=period,
            rows=[
                dict(meta=s["meta"], **s["rank_points"][period])
                for s in cohort["series"]
                if period in s["rank_points"]
            ],
        )

    def op_inventory(self, args):
        view = self.view()
        return self.cached(view, ("inventory",), view.inventory_view)

    def op_external_health(self, args):
        view = self.view()
        return self.cached(
            view, ("external_health",), lambda: view.source_health("external")
        )

    def op_reproduce(self, args):
        """The history payload of a saved assessment's energy-db input reference, re-read at its generation's cutoff
        and verified against its recorded fingerprint (energy/catalog.py reproduce)."""
        from backend.markets.energy.catalog import reproduce

        ref = args.get("ref") or {}
        if (
            not isinstance(ref.get("generation"), int)
            or not isinstance(ref.get("revision_cutoff"), int)
            or not isinstance(ref.get("sha256"), str)
            or len(ref["sha256"]) != 64
        ):
            raise Invalid("Invalid input reference")
        return reproduce(
            self.root,
            dict(ref, series_id=_series_id(ref.get("series_id"))),
            include_fred_archive=False,
        )

    def op_gas_storage(self, args):
        from backend.markets.energy import gas_storage

        view = self.view(args.get("generation"))

        def storage():
            configured = gas_storage.definitions(self.root)
            name = args.get("dataset")
            if name is not None:
                if name not in configured:
                    raise Invalid("Unknown EIA working gas dataset")
                configured = {name: configured[name]}
            series = gas_storage.published(view, configured)
            return dict(
                generation=view.generation,
                series=list(series.values()),
                incomplete=gas_storage.incomplete(series),
            )

        return self.cached(view, ("gas_storage", args.get("dataset")), storage)

    def op_gas_storage_weather(self, args):
        from backend.collectors.weather.supplemental import published_gas_comparison

        return published_gas_comparison(self.view())

    def op_gas_monthly(self, args):
        now = datetime.now(eia930.UTC)
        view = self.view(args.get("generation"))
        month = now.astimezone(gas_monthly.NEW_YORK).date().replace(day=1)

        def balance():
            configured = gas_monthly.definitions(self.root)
            unavailable = set()
            published = dict(
                gas_monthly.published(view, configured, now, unavailable=unavailable)
            )
            month = max(
                gas_monthly.coverage(published, gas_monthly.core(configured)),
                default=None,
            )
            series = [
                dict(
                    id=name,
                    label=cfg["description"],
                    code=cfg["series_id"],
                    group=cfg.get("group"),
                    unavailable=name in unavailable,
                    points=[
                        dict(date=p["date"], value=p["value"])
                        for p in published.get(name, ())
                    ],
                )
                for name, cfg in configured.items()
            ]
            return dict(month=month, series=series)

        return self.cached(view, ("gas_monthly", month), balance)

    def op_gas_generation(self, args):
        now = datetime.now(eia930.UTC)
        hour = now.replace(minute=0, second=0, microsecond=0)
        view = self.view(args.get("generation"))
        return self.cached(
            view,
            ("gas_generation", hour),
            lambda: eia930.summarize_hours(eia930.published_hours(view, hour), hour),
        )

    def op_oil_fundamentals(self, args):
        from backend.analytics.assessment.oil_fundamentals import load

        # The WPSR archive updates independently of published catalog generations.
        return load(self.view())

    def op_gas_fundamentals(self, args):
        from backend.analytics.assessment.gas_fundamentals import load

        return load(self.root)

    # -- saved oil-market assessments (assessment/api.py; research.duckdb) ------------------------------------
    def op_oil_market(self, args):
        from backend.analytics.assessment import api

        if args.get("history"):
            return api.history(self.root)
        if args.get("head"):
            return api.head(self.root, args.get("id") or None)
        entry, content = api.snapshot(self.root, args.get("id") or None)
        return Raw(
            content.decode()
        )  # the exact verified snapshot bytes (canonical JSON)

    def op_oil_market_input(self, args):
        from backend.analytics.assessment import api

        return api.input_payload(self.root, args.get("assessment"), args.get("series"))

    def op_oil_market_evidence(self, args):
        from backend.analytics.assessment import api

        offset = args.get("offset")
        return api.evidence(
            self.root,
            args.get("assessment"),
            args.get("dimension"),
            offset if isinstance(offset, int) else 0,
            args.get("q") or "",
        )

    def op_oil_market_labels(self, args):
        from backend.analytics.assessment import api

        return api.labels(self.root)

    def op_oil_market_audit(self, args):
        from backend.analytics.assessment import api

        return api.audit(self.root)

    # -- collector run log (system.sqlite; formerly one `python -m backend.storage run-log` process per request) --------
    def op_run_log(self, args):
        import backend.storage as storage
        from backend.storage import system

        sources, datasets = args.get("sources") or [], args.get("datasets") or []
        if not all(isinstance(v, str) for v in [*sources, *datasets]):
            raise Invalid("Invalid run-log filter")
        return system.run_log(storage.for_root(self.root), sources, datasets)

    def handle(self, request):
        op = getattr(self, f"op_{request.get('op')}", None)
        if op is None:
            raise Invalid(f"Unknown operation: {request.get('op')}")
        return op(request.get("args") or {})


def answer(out, request_id, result):
    """Write one successful answer line: a value, Raw JSON or a Stream of JSON pieces."""
    if isinstance(result, Stream):
        out.write(f'{{"id":{json.dumps(request_id)},"ok":true,"result":')
        try:
            for part in result.parts:
                out.write(part)
        except BaseException:
            out.write(
                "\n"
            )  # end the partial line: the client discards it and reads the error line next
            raise
        out.write("}\n")
    else:
        body = result if isinstance(result, Raw) else _dump(result)
        out.write(f'{{"id":{json.dumps(request_id)},"ok":true,"result":{body}}}\n')


def main(root=None):
    root = Path(root or ROOT)
    worker = Worker(root)
    out = sys.stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        started = time.perf_counter()
        request, failure = {}, None
        try:
            request = json.loads(line)
            if not isinstance(
                request, dict
            ):  # the error path below reads request.get('id')
                request = {}
                raise Invalid("A request is one JSON object per line")
            result = worker.handle(request)
            answer(out, request.get("id"), result)
        except LockTimeout as error:
            failure = ("busy", str(error))
        except NotPublished as error:
            failure = ("not_published", str(error))
        except Unpublished as error:
            failure = ("not_published", str(error))
        except AssessmentInvalid as error:
            failure = ("invalid", str(error))
        except SeriesNotFound as error:
            failure = ("not_found", str(error))
        except (Invalid, json.JSONDecodeError) as error:
            failure = ("invalid", str(error))
        except IntegrityError as error:
            failure = ("integrity", str(error))
        except Exception as error:  # report and keep serving
            failure = ("error", f"{type(error).__name__}: {error}")
        if failure:
            failure = (
                failure[0],
                redact_sensitive_text(failure[1], include_environment=True),
            )
            out.write(
                _dump(
                    dict(
                        id=request.get("id"),
                        ok=False,
                        kind=failure[0],
                        error=failure[1],
                    )
                )
                + "\n"
            )
        out.flush()
        elapsed = (time.perf_counter() - started) * 1000
        if elapsed >= SLOW_MS or failure:
            print(
                _dump(
                    dict(
                        event="energy.serve",
                        op=request.get("op"),
                        ms=round(elapsed),
                        ok=not failure,
                        kind=failure and failure[0],
                        error=failure and failure[1],
                    )
                ),
                file=sys.stderr,
                flush=True,
            )


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, exit_on_term)
    main(sys.argv[1] if len(sys.argv) > 1 else None)
