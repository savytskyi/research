from io import BytesIO
import json
from pathlib import Path
import tempfile
from requests import HTTPError
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape
from zipfile import ZipFile

from backend.collectors.energy_institute.workbook import parse
from backend.collectors.energy_institute.adapter import load
from backend.collectors.energy_institute.sync import (
    sync,
    sync_primary,
    check_current,
    discover,
    official,
    CLEAN,
    PRIMARY_CLEAN,
)
from backend.collectors.energy_institute.validate import validate
from backend.markets.energy.store import Store
from backend.markets.energy.publish import publish
from backend.markets.energy.units import convert
from tests import energy_published as published

URL = "https://www.energyinst.org/__data/assets/excel_doc/0010/123/EI-stats-review-all-data-2026.xlsx"
SHEETS = [
    ("Oil Production - barrels", "Thousand barrels daily"),
    ("Oil Consumption - barrels", "Thousand barrels daily"),
    ("Oil Refinery Capacities", "Thousand barrels daily"),
    ("Oil Refinery Throughput", "Thousand barrels daily"),
    ("Gas Production - Bcm", "Billion cubic metres"),
    ("Gas Consumption - Bcm", "Billion cubic metres"),
    ("Coal Consumption - EJ", "Exajoules"),
    ("Electricity Generation", "Terawatt-hours"),
    ("Primary Energy Consumption", "Exajoules"),
    ("Solar Generation - TWh", "Terawatt-hours"),
]


def workbook(
    value=10, missing=False, duplicate=False, unit=None, edition=None, last_year=2025
):
    """Synthetic OOXML layout fixture; never represented as official observations."""
    layout = SHEETS + ([("Contents", "")] if edition else [])
    out = BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            + "".join(
                f'<sheet name="{name}" r:id="r{i}" />'
                for i, (name, _) in enumerate(layout)
            )
            + "</sheets></workbook>",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            "<Relationships>"
            + "".join(
                f'<Relationship Id="r{i}" Target="worksheets/s{i}.xml" />'
                for i in range(len(layout))
            )
            + "</Relationships>",
        )

        def text(ref, s):
            return f'<c r="{ref}" t="inlineStr"><is><t>{escape(s)}</t></is></c>'

        def number(ref, n):
            return f'<c r="{ref}"><v>{n}</v></c>'

        for i, (_, u) in enumerate(layout):
            rows = [
                "<row>" + text("A1", unit or u) + "</row>",
                "<row>"
                + number("B2", 1965)
                + number("C2", 2000)
                + number("D2", last_year)
                + "</row>",
                "<row>"
                + text("A3", "US")
                + number("B3", value)
                + text("C3", ".." if missing else "0")
                + number("D3", 20)
                + "</row>",
                "<row>"
                + text("A4", "Total World")
                + number("B4", 100)
                + number("D4", 200)
                + "</row>",
            ]
            if duplicate:
                rows.append(rows[2])
            if layout[i][0] == "Contents":
                rows = [
                    "<row>"
                    + text(
                        "A1",
                        f"{edition} Energy Institute Statistical Review of World Energy",
                    )
                    + "</row>"
                ]
            z.writestr(
                f"xl/worksheets/s{i}.xml",
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                + "".join(rows)
                + "</sheetData></worksheet>",
            )
    return out.getvalue()


def column(index):
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def xlsx(sheets):
    """Minimal OOXML workbook from [(sheet name, [ {column index: str | number}, ... one dict per row ])]."""
    out = BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            + "".join(
                f'<sheet name="{escape(name)}" r:id="r{i}" />'
                for i, (name, _) in enumerate(sheets)
            )
            + "</sheets></workbook>",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            "<Relationships>"
            + "".join(
                f'<Relationship Id="r{i}" Target="worksheets/s{i}.xml" />'
                for i in range(len(sheets))
            )
            + "</Relationships>",
        )
        for i, (_, rows) in enumerate(sheets):
            xml = []
            for r, row in enumerate(rows, 1):
                cells = "".join(
                    f'<c r="{column(c)}{r}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'
                    if isinstance(v, str)
                    else f'<c r="{column(c)}{r}"><v>{float(v)!r}</v></c>'
                    for c, v in sorted(row.items())
                )
                xml.append(f'<row r="{r}">{cells}</row>')
            z.writestr(
                f"xl/worksheets/s{i}.xml",
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                + "".join(xml)
                + "</sheetData></worksheet>",
            )
    return out.getvalue()


def annual_sheets(value=10):
    """The country-history sheets of workbook(), as rows for xlsx()."""
    return [
        (
            name,
            [
                {0: unit},
                {1: 1965, 2: 2000, 3: 2025},
                {0: "US", 1: value, 2: "0", 3: 20},
                {0: "Total World", 1: 100, 3: 200},
            ],
        )
        for name, unit in SHEETS
    ]


# Synthetic stand-in for the 2024 edition's primary energy sheet: the official layout (title, growth annotation right
# of the years, Exajoules header, 1965-2023, aggregates and trailing notes) with invented values.
PRIMARY_2024_COUNTRIES = ("Canada", "US", "China")


def primary_2024_value(country, year):
    return round(
        1.5 + 0.25 * PRIMARY_2024_COUNTRIES.index(country) + 0.03125 * (year - 1965), 5
    )


def primary_2024_workbook():
    years = range(1965, 2024)
    header = {0: "Exajoules", **{1 + i: y for i, y in enumerate(years)}}
    rows = [
        {0: "Primary Energy: Consumption*"},
        {len(years) + 2: "Growth rate per annum"},
        header,
        {},
    ]
    rows += [
        {0: c, **{1 + i: primary_2024_value(c, y) for i, y in enumerate(years)}}
        for c in PRIMARY_2024_COUNTRIES
    ]
    rows += [
        {0: "Total North America", **{1 + i: 9.0 for i in range(len(years))}},
        {0: "OECD", **{1 + i: 9.0 for i in range(len(years))}},
    ]
    rows += [
        {0: "* Synthetic note: non-fossil electricity on an input-equivalent basis."},
        {0: "^ Synthetic note: less than 0.005."},
    ]
    contents = [
        {0: "2024 Energy Institute Statistical Review of World Energy"},
        {0: "Synthetic test workbook; values are invented."},
    ]
    return xlsx(
        [
            ("Contents", contents),
            ("Primary energy cons - EJ", rows),
            ("Definitions", [{0: "Synthetic definition."}]),
        ]
    )


class Response:
    def __init__(self, content=b"", status=200, headers=None):
        self.content = content
        self.status_code = status
        self.headers = headers or {}
        self.text = content.decode(errors="replace")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise HTTPError(f"HTTP {self.status_code}", response=self)


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


class EnergyInstituteTests(unittest.TestCase):
    def test_full_history_units_country_provenance_and_gaps(self):
        data = parse(workbook(missing=True), URL)
        self.assertEqual(len(data["series"]), 10)
        self.assertIn("Total World", data["excluded_geographies"])
        series, points = list(load(json.dumps(data).encode()))[0]
        self.assertEqual(series.country, "US")
        self.assertEqual(series.unit, "kb/d")
        self.assertEqual(points[0].period, "1965")
        self.assertIsNone(points[1].value)
        self.assertEqual(points[0].original_unit, "Thousand barrels daily")
        self.assertEqual(series.source_series_id, "Oil Production - barrels")
        self.assertEqual(
            list(load(json.dumps(parse(workbook(), URL)).encode()))[0][1][1].value, 0
        )
        self.assertAlmostEqual(convert(1, "EJ", "TWh").value, 277.7777777778)
        with self.assertRaises(ValueError):
            convert(1, "bcm", "EJ")

    def test_reject_bad_values_units_and_duplicates(self):
        for kwargs in (
            {"value": -1},
            {"duplicate": True},
            {"unit": "ambiguous barrels"},
            {"value": "NaN"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                parse(workbook(**kwargs), URL)
        with self.assertRaises(Exception):
            parse(b"<html>challenge</html>", URL)

    def test_discovery_only_official_all_data_workbooks(self):
        html = f'<a href="{URL}">Statistical Review of World Energy Data</a><a href="/narrow-2026.xlsx">Narrow</a><a href="/tracker-2026.xlsx">Tracker</a>'
        self.assertEqual(discover(html), URL)
        with self.assertRaises(ValueError):
            discover("<table><tr><td>1</td></tr></table>")
        for url in (
            "https://evil.example/file.xlsx",
            "http://energyinst.org/file.xlsx",
            "https://energyinst.org.evil.example/file.xlsx",
        ):
            with self.assertRaises(ValueError):
                official(url)

    def test_monthly_cache_conditional_get_hash_skip_repair_and_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 10, 6, tzinfo=timezone.utc)
            first = Session([Response(workbook(), headers={"ETag": "v1"})])
            sync(root, url=URL, session=first, now=now)
            self.assertTrue(validate(root))
            original = (root / CLEAN).read_bytes()
            none = Session([])
            sync(root, session=none, now=now + timedelta(days=1))
            self.assertEqual(none.calls, [])
            index = Response(f'<a href="{URL}">all-data</a>'.encode())
            unchanged = Session([index, Response(status=304)])
            with patch(
                "backend.collectors.energy_institute.sync.parse",
                side_effect=AssertionError("Must not parse unchanged data"),
            ):
                sync(root, session=unchanged, now=now + timedelta(days=31))
            self.assertEqual(unchanged.calls[1][1]["headers"], {"If-None-Match": "v1"})
            self.assertEqual((root / CLEAN).read_bytes(), original)
            with self.assertRaises(Exception):
                sync(
                    root,
                    force=True,
                    url=URL,
                    session=Session([Response(b"not a workbook")]),
                    now=now,
                )
            self.assertEqual((root / CLEAN).read_bytes(), original)
            (root / CLEAN).write_bytes(b"corrupt")
            sync(root, url=URL, session=Session([Response(status=304)]), now=now)
            self.assertEqual((root / CLEAN).read_bytes(), original)

    def test_current_gated_release_never_falls_back_to_archive(self):
        for href in ("", ' href="#"', ' href="javascript:void(0)"'):
            with self.assertRaisesRegex(ValueError, "archive fallback refused"):
                discover(
                    f'<button data-report-type="all-data-xlsx"{href}>All data</button><a href="{URL}">2025 archive</a>'
                )

    def test_local_import_cache_changed_file_and_raw_repair(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            local = root / "download.xlsx"
            local.write_bytes(workbook())
            now = datetime(2026, 10, 7, tzinfo=timezone.utc)
            none = Session([])
            state = sync(root, workbook=local, session=none, now=now)
            self.assertEqual(none.calls, [])
            self.assertIsNone(json.loads((root / CLEAN).read_text())["edition"])
            with patch(
                "backend.collectors.energy_institute.sync.parse",
                side_effect=AssertionError("Repeated import must skip parsing"),
            ):
                sync(root, workbook=local, session=none, now=now)
            raw = root / "data/raw/energy_institute" / f"{state['raw_sha256']}.xlsx"
            raw.unlink()
            sync(root, session=none, now=now)
            self.assertTrue(validate(root))
            local.write_bytes(workbook(value=12))
            state = sync(root, session=none, now=now)
            self.assertEqual(
                json.loads((root / CLEAN).read_text())["series"][0]["points"][0][
                    "value"
                ],
                12,
            )
            raw = root / "data/raw/energy_institute" / f"{state['raw_sha256']}.xlsx"
            raw.write_bytes(b"corrupted")
            with self.assertRaisesRegex(ValueError, "raw workbook checksum"):
                validate(root)

    def test_parser_upgrade_repairs_from_cached_raw_without_network(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 10, 7, tzinfo=timezone.utc)
            sync(root, url=URL, session=Session([Response(workbook())]), now=now)
            state_path = root / "state/energy_institute.json"
            state = json.loads(state_path.read_text())
            state["parser_version"] = 0
            state_path.write_text(json.dumps(state))
            none = Session([])
            sync(root, session=none, now=now)
            self.assertEqual(none.calls, [])
            self.assertTrue(validate(root))
            (root / CLEAN).write_bytes(b"corrupted")
            sync(root, session=none, now=now)
            self.assertTrue(validate(root))

    def test_remote_refresh_never_rolls_back_to_remembered_local_download(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            local = root / "download.xlsx"
            local.write_bytes(workbook(value=10))
            now = datetime(2026, 10, 7, tzinfo=timezone.utc)
            sync(root, workbook=local, session=Session([]), now=now)
            later = now + timedelta(days=31)
            remote = sync(
                root,
                url=URL,
                session=Session(
                    [Response(workbook(value=30), headers={"ETag": "new"})]
                ),
                now=later,
            )
            none = Session([])
            with patch(
                "backend.collectors.energy_institute.sync.parse",
                side_effect=AssertionError("Old local file must not be imported"),
            ):
                sync(root, session=none, now=later + timedelta(days=1))
            self.assertEqual(
                json.loads((root / CLEAN).read_text())["series"][0]["points"][0][
                    "value"
                ],
                30,
            )
            # Legacy manifests also recognize a previously cached local download.
            state_path = root / "state/energy_institute.json"
            old_state = json.loads(state_path.read_text())
            old_state.pop("local_workbook_sha256")
            state_path.write_text(json.dumps(old_state))
            sync(root, session=none, now=later + timedelta(days=1))
            self.assertEqual(
                json.loads((root / CLEAN).read_text())["series"][0]["points"][0][
                    "value"
                ],
                30,
            )
            # Repair and parser upgrades prefer the latest cached bytes, not the old local file.
            (root / CLEAN).write_bytes(b"corrupt")
            repaired = sync(root, session=none, now=later + timedelta(days=2))
            self.assertEqual(repaired["raw_sha256"], remote["raw_sha256"])
            self.assertEqual(repaired["checked_at"], remote["checked_at"])
            self.assertEqual(repaired["etag"], "new")
            self.assertEqual(none.calls, [])
            self.assertTrue(validate(root))
            # An actual replacement of the watched file is still detected.
            local.write_bytes(workbook(value=40))
            sync(root, session=none, now=later + timedelta(days=3))
            self.assertEqual(
                json.loads((root / CLEAN).read_text())["series"][0]["points"][0][
                    "value"
                ],
                40,
            )

    def test_force_check_still_contacts_source_when_clean_cache_needs_repair(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 10, 7, tzinfo=timezone.utc)
            sync(
                root,
                url=URL,
                session=Session([Response(workbook(), headers={"ETag": "v1"})]),
                now=now,
            )
            (root / CLEAN).write_bytes(b"corrupt")
            later = now + timedelta(days=1)
            session = Session(
                [
                    Response(f'<a href="{URL}">All data</a>'.encode()),
                    Response(status=304),
                ]
            )
            state = sync(root, force=True, session=session, now=later)
            self.assertEqual(len(session.calls), 2)
            self.assertEqual(state["checked_at"], later.isoformat())
            self.assertEqual(state["etag"], "v1")
            self.assertTrue(validate(root))

    def test_historical_primary_import_is_separate_and_strict(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            local = root / "2024.xlsx"
            local.write_bytes(workbook(edition=2024, last_year=2023))
            now = datetime(2026, 10, 9, tzinfo=timezone.utc)
            sync(root, url=URL, session=Session([Response(workbook())]), now=now)
            before = (root / CLEAN).read_bytes()
            self.assertEqual(
                sync_primary(root, workbook=local, session=Session([]), now=now)[
                    "status"
                ],
                "ok",
            )
            self.assertTrue(validate(root, primary=True))
            payload = json.loads((root / PRIMARY_CLEAN).read_bytes())
            self.assertEqual(len(payload["series"]), 1)
            definition, points = list(load((root / PRIMARY_CLEAN).read_bytes()))[0]
            self.assertEqual(
                definition.scope, "ei_primary_energy_fossil_fuel_equivalent_2024"
            )
            self.assertTrue(definition.metadata["historical_only"])
            self.assertEqual(points[-1].period, "2023")
            self.assertEqual(definition.source_series_id, "Primary Energy Consumption")
            self.assertEqual((root / CLEAN).read_bytes(), before)
            with patch(
                "backend.collectors.energy_institute.sync.parse",
                side_effect=AssertionError("Frozen archive must not be parsed again"),
            ):
                sync_primary(root, session=Session([]), now=now + timedelta(days=400))
            previous = (root / PRIMARY_CLEAN).read_bytes()
            for content in (
                workbook(edition=2026),
                workbook(edition=2024),
                workbook(edition=2024, last_year=2023, unit="Terawatt-hours"),
            ):
                local.write_bytes(content)
                with self.assertRaises(ValueError):
                    sync_primary(root, workbook=local, session=Session([]), now=now)
                self.assertEqual((root / PRIMARY_CLEAN).read_bytes(), previous)
            self.assertTrue(validate(root, primary=True))

    def test_archive_failure_is_visible_throttled_and_keeps_current(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 10, 9, tzinfo=timezone.utc)
            sync(root, url=URL, session=Session([Response(workbook())]), now=now)
            original = (root / CLEAN).read_bytes()
            health = sync_primary(
                root, session=Session([Response(status=403)]), now=now
            )
            self.assertEqual(health["status"], "error")
            self.assertIn("--primary-workbook", health["manual_action"])
            none = Session([])
            sync_primary(root, session=none, now=now + timedelta(days=1))
            self.assertEqual(none.calls, [])
            self.assertEqual((root / CLEAN).read_bytes(), original)
            store = Store(root)
            try:
                store.ingest("Energy Institute", "annual", load, root / CLEAN)
                self.assertEqual(
                    publish(store)["source_health"][
                        "Energy Institute historical primary energy"
                    ]["status"],
                    "error",
                )
            finally:
                store.close()

    def test_complete_energy_sync_collects_validates_normalizes_publishes_and_revises(
        self,
    ):
        from backend.markets.energy.sync import sync as energy_sync
        from backend.markets.energy.registry import run_sources, SourcePipeline
        from backend.markets.energy.adapters import Dataset

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 10, 9, tzinfo=timezone.utc)
            local = root / "current.xlsx"
            local.write_bytes(workbook(value=10))

            def step(path, timeout):
                if path == "energy_institute/sync.py":
                    sync(root, workbook=local, session=Session([]), now=now)
                else:
                    validate(root)
                return 0

            def collect(_, sources=None):
                with patch(
                    "backend.markets.energy.registry.SOURCE_PIPELINES",
                    (
                        SourcePipeline(
                            "Energy Institute",
                            "energy_institute/sync.py",
                            "energy_institute/validate.py",
                        ),
                    ),
                ):
                    return run_sources(step, sources)

            dataset = Dataset("Energy Institute", "annual", CLEAN, load)
            with (
                patch(
                    "backend.markets.energy.sync.run_sources",
                    side_effect=collect,
                ),
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
            ):
                energy_sync(root)
                store = Store(root)
                first = store.db.execute(
                    "SELECT count(*) FROM sync_runs WHERE dataset='annual'"
                ).fetchone()[0]
                store.close()
                with patch(
                    "backend.collectors.energy_institute.sync.parse",
                    side_effect=AssertionError("unchanged data must skip parsing"),
                ):
                    energy_sync(root)
                store = Store(root)
                self.assertEqual(
                    store.db.execute(
                        "SELECT count(*) FROM sync_runs WHERE dataset='annual'"
                    ).fetchone()[0],
                    first,
                )
                store.close()
                local.write_bytes(workbook(value=12))
                energy_sync(root)
                store = Store(root)
                self.assertEqual(
                    store.db.execute(
                        "SELECT revised FROM sync_runs WHERE dataset='annual' ORDER BY id DESC LIMIT 1"
                    ).fetchone()[0],
                    10,
                )
                store.close()
                self.assertFalse(
                    (root / "data/energy/current.json").exists()
                )  # no file publication
                self.assertIn(
                    "Energy Institute",
                    {s["source"] for s in published.catalog(root)["series"]},
                )

    def test_2024_primary_history_layout(self):
        data = parse(primary_2024_workbook(), URL, primary_only=True)
        self.assertEqual(data["edition"], 2024)
        self.assertEqual(len(data["series"]), 3)
        self.assertEqual(
            data["excluded_geographies"], {"Total North America": 1, "OECD": 1}
        )
        us = next(s for s in data["series"] if s["country"] == "US")
        self.assertEqual(us["source_series_id"], "Primary energy cons - EJ")
        self.assertEqual(us["source_title"], "Primary Energy: Consumption*")
        self.assertEqual(len(us["points"]), 59)
        self.assertEqual(
            (us["points"][0]["period"], us["points"][-1]["period"]), ("1965", "2023")
        )
        self.assertAlmostEqual(us["points"][0]["value"], primary_2024_value("US", 1965))
        self.assertAlmostEqual(
            us["points"][-1]["value"], primary_2024_value("US", 2023)
        )
        self.assertTrue(any("input-equivalent" in n for n in us["notes"]))
        list(load(json.dumps(data).encode()))

    def test_failed_current_checks_are_throttled_without_hiding_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 10, 9, tzinfo=timezone.utc)
            local = root / "current.xlsx"
            local.write_bytes(workbook())
            check_current(root, workbook=local, session=Session([]), now=now)
            original = (root / CLEAN).read_bytes()
            with self.assertRaises(HTTPError):
                check_current(
                    root, force=True, session=Session([Response(status=503)]), now=now
                )
            none = Session([])
            with self.assertRaisesRegex(ValueError, "retry deferred"):
                check_current(root, session=none, now=now + timedelta(days=1))
            self.assertEqual(none.calls, [])
            self.assertEqual((root / CLEAN).read_bytes(), original)
            local.write_bytes(workbook(value=15))
            check_current(root, session=none, now=now + timedelta(days=1))
            self.assertEqual(
                json.loads((root / CLEAN).read_bytes())["series"][0]["points"][0][
                    "value"
                ],
                15,
            )

    def test_http_403_sets_manual_import_hold_and_clears_on_recovery(self):
        from backend.common.source_hold import read_hold

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            now = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
            with self.assertRaises(HTTPError):
                check_current(
                    root, force=True, session=Session([Response(status=403)]), now=now
                )
            health = json.loads(
                (root / "state/energy_institute_health.json").read_text()
            )
            self.assertEqual(health["status"], "permission_required")
            hold = read_hold(root, "energy_institute", now=now)
            self.assertIsNotNone(hold)
            self.assertEqual(hold["kind"], "manual_import")
            local = root / "ei.xlsx"
            local.write_bytes(workbook(value=22))
            check_current(root, workbook=local, session=Session([]), now=now)
            self.assertIsNone(read_hold(root, "energy_institute", now=now))

    def test_revision_store_and_publication(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "annual.json"
            store = Store(root)
            try:
                path.write_text(json.dumps(parse(workbook(), URL)))
                self.assertTrue(store.ingest("Energy Institute", "annual", load, path))
                catalog = publish(store)
                self.assertEqual(len(catalog["series"]), 10)
                self.assertEqual(catalog["series"][0]["first_date"], "1965-01-01")
                path.write_text(json.dumps(parse(workbook(value=11), URL)))
                self.assertTrue(store.ingest("Energy Institute", "annual", load, path))
                self.assertEqual(
                    store.db.execute(
                        "SELECT revised FROM sync_runs ORDER BY id DESC LIMIT 1"
                    ).fetchone()[0],
                    10,
                )
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
