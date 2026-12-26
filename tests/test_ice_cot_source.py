"""ICE COT collection: the current-year file moved to /publicdocs/cot_report/automated/ while the old /futures/ copy
stayed online, frozen at the 3 Nov 2026 report. The collector reads every candidate URL and keeps the freshest."""

from pathlib import Path
from types import SimpleNamespace
from datetime import timezone
from unittest.mock import Mock, patch
import csv
import io
import json
import sys
import tempfile
import unittest

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.collectors.cftc import _sync as cot_sync  # noqa: E402
from backend.markets.energy import cot_health  # noqa: E402
from backend.common import data_providers  # noqa: E402
from backend.common.release_schedule import release_status  # noqa: E402
from backend.orchestration import source_status  # noqa: E402

BRENT_FUT = "ICE Brent Crude Futures - ICE Futures Europe"
BRENT_FO = "ICE Brent Crude Futures and Options - ICE Futures Europe"
COLUMNS = [
    "Market_and_Exchange_Names",
    "As_of_Date_In_Form_YYMMDD",
    "As_of_Date_Form_MM/DD/YYYY",
    "FutOnly_or_Combined",
    "Contract_Units",
    "Open_Interest_All",
    "Prod_Merc_Positions_Long_All",
    "Prod_Merc_Positions_Short_All",
    "Swap_Positions_Long_All",
    "Swap_Positions_Short_All",
    "Swap_Positions_Spread_All",
    "M_Money_Positions_Long_All",
    "M_Money_Positions_Short_All",
    "M_Money_Positions_Spread_All",
    "Other_Rept_Positions_Long_All",
    "Other_Rept_Positions_Short_All",
    "Other_Rept_Positions_Spread_All",
    "NonRept_Positions_Long_All",
    "NonRept_Positions_Short_All",
]
# Shape of the official rows (contracts); managed money / other reportables as in the ICE file for these dates.
WEEKS = {
    "2026-11-03": dict(
        fut=(290089, 118486, 204684, 140422), fo=(302146, 120176, 175072, 194757)
    ),
    "2026-11-10": dict(
        fut=(266349, 135118, 176378, 141673), fo=(271030, 137170, 208483, 165479)
    ),
}


def ice_csv(dates):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for day in dates:
        y, m, d = day.split("-")
        for market, flag, (mml, mms, otl, ots) in (
            (BRENT_FUT, "FutOnly", WEEKS[day]["fut"]),
            (BRENT_FO, "Combined", WEEKS[day]["fo"]),
        ):
            oi = 4_000_000 if flag == "Combined" else 3_000_000
            writer.writerow(
                [
                    market,
                    f"{y[2:]}{m}{d}",
                    f"{m}/{d}/{y}",
                    flag,
                    "(CONTRACTS OF 1,000 BARRELS)",
                    oi,
                    1,
                    1,
                    1,
                    1,
                    0,
                    mml,
                    mms,
                    0,
                    otl,
                    ots,
                    0,
                    1,
                    1,
                ]
            )
    return ("\ufeff" + out.getvalue()).encode()


def not_found(url):
    response = requests.Response()
    response.status_code, response.url = 404, url
    return requests.HTTPError(f"404 for {url}", response=response)


class FixedNow(cot_sync.datetime):
    moment = None

    @classmethod
    def now(cls, tz=None):
        return cls.moment


def at(text):
    return cot_sync.datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class IceSyncHarness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "state").mkdir()
        self.year = cot_sync.datetime.now().year

    def tearDown(self):
        self.temp.cleanup()

    def run_sync(self, served, now=None, start=None):
        """Run ICE sync with fixture bytes, exceptions or missing responses."""

        def fake_get(url, **_):
            body = served.get(url)
            if isinstance(body, Exception):
                raise body
            if body is None:
                raise not_found(url)
            return SimpleNamespace(content=body)

        root = self.root
        FixedNow.moment = now or cot_sync.datetime(self.year, 11, 16, 12)
        with (
            patch.object(cot_sync, "DATA", root / "data"),
            patch.object(cot_sync, "STATE", root / "state"),
            patch.object(cot_sync, "datetime", FixedNow),
            patch.object(cot_sync, "get", side_effect=fake_get),
            patch.object(cot_sync, "append_run_log"),
            patch.object(cot_sync, "print_summary"),
            patch("builtins.print"),
        ):
            detail = cot_health.run_fetch(
                root,
                "ICE",
                lambda: cot_sync._sync_year_files(
                    "ICE",
                    cot_sync.ICE_URLS,
                    start or self.year,
                    ".csv",
                    cot_sync._read_ice_csv,
                ),
            )
            health = json.loads((root / "state" / "ice_fetch_health.json").read_text())
            self.files = json.loads(
                (root / "state" / "ice_cot_manifest.json").read_text()
            )["files"]
            manifest = self.files.get(str(FixedNow.moment.year), {})
            futures = cot_sync.extract_market("brent_ice")
            combined = cot_sync.extract_market(
                "brent_ice_fo", cot_sync.FUTURES_OPTIONS_COMBINED
            )
        return detail, health, manifest, futures, combined

    def urls(self, year=None):
        return [
            template.format(year=year or self.year) for template in cot_sync.ICE_URLS
        ]


class IceCandidateUrlTests(IceSyncHarness):
    def test_frozen_legacy_copy_never_hides_the_newer_automated_file(self):
        automated, legacy = self.urls()
        self.assertIn("/cot_report/automated/", automated)
        # Real case: the /futures/ copy still ended at 3 Nov when the automated file had 10 Nov.
        detail, health, manifest, futures, combined = self.run_sync(
            {
                automated: ice_csv(["2026-11-03", "2026-11-10"]),
                legacy: ice_csv(["2026-11-03"]),
            }
        )
        self.assertEqual(manifest["url"], automated)
        self.assertEqual(manifest["latest_position_date"], "2026-11-10")
        self.assertEqual(health["status"], "ok")
        self.assertIn("latest position date 2026-11-10", health["detail"])
        self.assertIn(automated, health["detail"])
        self.assertEqual(list(futures.observation_date), ["2026-11-03", "2026-11-10"])
        # Futures-only and combined rows of the same file stay separate reports.
        self.assertEqual(futures.iloc[-1].managed_money_net, 266349 - 135118)
        # Combined (futures + options) managed money from the official rows, not from any third-party figure.
        last = combined.iloc[-1]
        self.assertEqual(last.observation_date, "2026-11-10")
        self.assertEqual(last.managed_money_net, 271030 - 137170)
        self.assertEqual(
            last.managed_money_net_wow_change, (271030 - 137170) - (302146 - 120176)
        )
        self.assertEqual(
            last.other_reportable_net - combined.iloc[-2].other_reportable_net,
            (208483 - 165479) - (175072 - 194757),
        )

    def test_order_does_not_matter_the_latest_position_date_wins(self):
        automated, legacy = self.urls()
        _, _, manifest, futures, _ = self.run_sync(
            {
                automated: ice_csv(["2026-11-03"]),
                legacy: ice_csv(["2026-11-03", "2026-11-10"]),
            }
        )
        self.assertEqual(manifest["url"], legacy)
        self.assertEqual(futures.observation_date.iloc[-1], "2026-11-10")

    def test_equal_latest_dates_prefer_the_canonical_automated_url(self):
        automated, legacy = self.urls()
        _, _, manifest, _, _ = self.run_sync(
            {
                automated: ice_csv(["2026-11-03", "2026-11-10"]),
                legacy: ice_csv(["2026-11-10", "2026-11-03"]),
            }
        )
        self.assertEqual(manifest["url"], automated)
        self.assertEqual(
            manifest["sha256"],
            cot_sync.sha256_bytes(ice_csv(["2026-11-03", "2026-11-10"])),
        )

    def test_a_missing_candidate_falls_back_to_the_other(self):
        automated, legacy = self.urls()
        _, _, manifest, _, _ = self.run_sync(
            {automated: None, legacy: ice_csv(["2026-11-03", "2026-11-10"])}
        )
        self.assertEqual(manifest["url"], legacy)

    def test_preferred_timeout_falls_back_to_the_mirror(self):
        automated, legacy = self.urls()
        _, _, manifest, _, _ = self.run_sync(
            {
                automated: requests.ReadTimeout("preferred source timed out"),
                legacy: ice_csv(["2026-11-03"]),
            }
        )
        self.assertEqual(manifest["url"], legacy)

    def test_mirror_connection_failure_keeps_the_preferred_candidate(self):
        automated, legacy = self.urls()
        _, _, manifest, _, _ = self.run_sync(
            {
                automated: ice_csv(["2026-11-03", "2026-11-10"]),
                legacy: requests.ConnectionError("mirror disconnected"),
            }
        )
        self.assertEqual(manifest["url"], automated)

    def test_all_transport_failures_raise_the_first_error(self):
        automated, legacy = self.urls()
        first = requests.ReadTimeout("preferred source timed out")
        with self.assertRaises(requests.ReadTimeout) as raised:
            self.run_sync(
                {
                    automated: first,
                    legacy: requests.ConnectionError("mirror disconnected"),
                }
            )
        self.assertIs(raised.exception, first)

    def test_provider_denial_stops_before_transport_or_fallback(self):
        reader, retain = Mock(), Mock()
        with (
            patch.object(
                data_providers, "require", wraps=data_providers.require
            ) as require,
            patch.object(data_providers, "enabled", return_value=False),
            patch.object(requests, "get") as transport,
            self.assertRaisesRegex(data_providers.ProviderDisabled, "ice"),
        ):
            cot_sync._fetch_year(
                cot_sync.ICE_URLS, self.year, reader, at("2026-11-16T12:00"), retain
            )
        require.assert_called_once()
        transport.assert_not_called()
        retain.assert_not_called()
        reader.assert_not_called()

    def test_same_latest_date_does_not_hide_loss_of_the_combined_report(self):
        automated, _ = self.urls()
        original = ice_csv(["2026-11-03", "2026-11-10"])
        self.run_sync({automated: original})
        rows = original.decode().splitlines(keepends=True)
        shortened = "".join(line for line in rows if "Options" not in line).encode()
        with self.assertRaisesRegex(ValueError, "historical coverage loss"):
            self.run_sync({automated: shortened})
        raw = self.root / "data/raw/cftc/ice" / f"cot_{self.year}.csv"
        self.assertEqual(raw.read_bytes(), original)
        health = cot_health.fetch_health(self.root, "ICE")
        self.assertEqual(health["status"], "error")
        self.assertIn("historical coverage loss", health["detail"])

    def test_an_older_fallback_never_overwrites_newer_stored_data(self):
        automated, legacy = self.urls()
        self.run_sync(
            {
                automated: ice_csv(["2026-11-03", "2026-11-10"]),
                legacy: ice_csv(["2026-11-03"]),
            }
        )
        raw = (self.root / "data/raw/cftc/ice" / f"cot_{self.year}.csv").read_bytes()
        # The automated file is briefly unavailable; only the frozen mirror answers.
        _, health, manifest, futures, _ = self.run_sync(
            {automated: None, legacy: ice_csv(["2026-11-03"])}
        )
        self.assertEqual(
            (self.root / "data/raw/cftc/ice" / f"cot_{self.year}.csv").read_bytes(), raw
        )
        self.assertEqual(
            (manifest["url"], manifest["latest_position_date"]),
            (automated, "2026-11-10"),
        )
        self.assertEqual(futures.observation_date.iloc[-1], "2026-11-10")
        self.assertEqual(health["status"], "ok")
        self.assertIn("stored copy kept", health["detail"])

    def test_same_date_revisions_come_only_from_the_same_or_a_preferred_url(self):
        automated, legacy = self.urls()
        original, revised = (
            ice_csv(["2026-11-03", "2026-11-10"]),
            ice_csv(["2026-11-10", "2026-11-03"]),
        )
        self.run_sync({automated: original, legacy: None})
        # A mirror with the same latest date but other bytes does not replace the canonical copy...
        _, _, manifest, _, _ = self.run_sync({automated: None, legacy: revised})
        self.assertEqual(
            (manifest["url"], manifest["sha256"]),
            (automated, cot_sync.sha256_bytes(original)),
        )
        # ...while a revision at the canonical URL does.
        _, _, manifest, _, _ = self.run_sync({automated: revised, legacy: None})
        self.assertEqual(manifest["sha256"], cot_sync.sha256_bytes(revised))
        # A canonical file replaces a stored mirror copy on the same date.
        self.run_sync({automated: None, legacy: original})
        _, _, manifest, _, _ = self.run_sync({automated: original, legacy: original})
        self.assertEqual(manifest["url"], automated)

    def test_production_manifest_without_latest_date_takes_the_newer_automated_file(
        self,
    ):
        automated, legacy = self.urls()
        # Production state before this change: /futures/ copy stored, manifest has no latest_position_date.
        self.run_sync({automated: None, legacy: ice_csv(["2026-11-03"])})
        path = self.root / "state" / "ice_cot_manifest.json"
        manifest = json.loads(path.read_text())
        for entry in manifest["files"].values():
            entry.pop("latest_position_date")
        path.write_text(json.dumps(manifest))
        _, _, manifest, futures, _ = self.run_sync(
            {
                automated: ice_csv(["2026-11-03", "2026-11-10"]),
                legacy: ice_csv(["2026-11-03"]),
            }
        )
        self.assertEqual(
            (manifest["url"], manifest["latest_position_date"]),
            (automated, "2026-11-10"),
        )
        self.assertEqual(futures.observation_date.iloc[-1], "2026-11-10")

    def test_every_candidate_missing_is_an_error(self):
        with self.assertRaises(requests.HTTPError):
            self.run_sync({})

    def test_stale_but_valid_files_leave_fetch_ok_and_freshness_due(self):
        """Fetch success and data freshness are separate: two valid HTTP 200 files that both end at 3 Nov
        record an 'ok' fetch, while the release calendar and the scheduler still see the 10 Nov report as missing."""
        automated, legacy = self.urls()
        _, health, _, futures, _ = self.run_sync(
            {automated: ice_csv(["2026-11-03"]), legacy: ice_csv(["2026-11-03"])}
        )
        self.assertEqual(health["status"], "ok")
        latest = futures.observation_date.iloc[-1]
        self.assertEqual(latest, "2026-11-03")
        self.assertEqual(
            release_status("ice_cot", latest, at("2026-11-16T12:00"))["state"],
            "awaiting",
        )
        self.assertEqual(
            release_status("ice_cot", latest, at("2026-11-16T22:01"))["state"],
            "overdue",
        )
        source = {s["id"]: s for s in source_status.load_sources(ROOT)}["ice_cot"]
        decision = source_status.evaluate(
            source,
            at("2026-11-16T12:00"),
            latest=latest,
            last_success=at("2026-11-16T11:59"),
        )
        self.assertFalse(decision["received"])
        self.assertEqual(decision["expected_from"], "2026-11-07")
        received = source_status.evaluate(
            source,
            at("2026-11-16T12:00"),
            latest="2026-11-10",
            last_success=at("2026-11-16T11:59"),
        )
        self.assertTrue(received["received"])


class IceYearTransitionTests(IceSyncHarness):
    """January: the new year's file appears with the first report; the previous year's file keeps being re-checked
    until 1 Feb (late December report, corrections) wherever ICE serves it, and is kept if ICE stops serving it."""

    def test_new_year_before_its_first_report_keeps_checking_the_previous_year(self):
        automated, legacy = self.urls(2026)
        # December: 2026 lives at the automated URL.
        self.run_sync(
            {automated: ice_csv(["2026-11-03", "2026-11-10"])},
            now=cot_sync.datetime(2026, 12, 31, 12),
            start=2026,
        )
        # 2 Jan 2027: no 2027 file yet (404 everywhere: skipped, not an error); 2026 moved to /futures/ with the
        # final December week, and the automated copy is gone.
        WEEKS.setdefault("2026-12-29", WEEKS["2026-11-10"])
        served = {legacy: ice_csv(["2026-11-03", "2026-11-10", "2026-12-29"])}
        _, health, _, futures, _ = self.run_sync(
            served, now=cot_sync.datetime(2027, 1, 2, 12), start=2026
        )
        self.assertEqual(health["status"], "ok")
        self.assertEqual(self.files["2026"]["url"], legacy)
        self.assertEqual(futures.observation_date.iloc[-1], "2026-12-29")
        self.assertNotIn("2027", self.files)

    def test_a_past_year_no_longer_served_keeps_its_stored_copy(self):
        automated, _ = self.urls(2026)
        self.run_sync(
            {automated: ice_csv(["2026-11-03", "2026-11-10"])},
            now=cot_sync.datetime(2026, 12, 31, 12),
            start=2026,
        )
        new_automated, _ = self.urls(2027)
        WEEKS.setdefault("2027-01-05", WEEKS["2026-11-10"])
        _, health, _, futures, _ = self.run_sync(
            {new_automated: ice_csv(["2027-01-05"])},
            now=cot_sync.datetime(2027, 1, 9, 12),
            start=2026,
        )
        self.assertEqual(health["status"], "ok")
        self.assertIn(
            "2026 file no longer served (404); stored copy kept", health["detail"]
        )
        self.assertEqual(
            list(futures.observation_date), ["2026-11-03", "2026-11-10", "2027-01-05"]
        )
        self.assertEqual(self.files["2027"]["url"], new_automated)

    def test_the_current_year_missing_after_january_is_an_error(self):
        with self.assertRaises(requests.HTTPError):
            self.run_sync({}, now=cot_sync.datetime(2027, 2, 2, 12), start=2027)


if __name__ == "__main__":
    unittest.main()
