"""Point-in-time JODI crude basket vintages (jodi/vintages.py) from synthetic annual files and capture evidence."""

import csv
from datetime import datetime, timezone
import io
import json
import tempfile
import unittest
from pathlib import Path

from backend.collectors.jodi import vintages
from backend.common.snapshots import capture

COUNTRIES = ["AU", "BE", "CA", "DE", "ES", "FR", "GB", "IN", "IT", "JP", "KR", "NL"]
UTC = timezone.utc


def annual(year, last_month=12, values=None, extra=None):
    """One JODI primary annual file: CRUDEOIL/CLOSTLV/KBBL for every country through last_month, plus another flow."""
    out = io.StringIO()
    writer = csv.DictWriter(
        out,
        [
            "REF_AREA",
            "TIME_PERIOD",
            "ENERGY_PRODUCT",
            "FLOW_BREAKDOWN",
            "UNIT_MEASURE",
            "OBS_VALUE",
            "ASSESSMENT_CODE",
        ],
    )
    writer.writeheader()
    for country in COUNTRIES + list(extra or {}):
        months = (extra or {}).get(country, range(1, last_month + 1))
        for m in months:
            period = f"{year}-{m:02d}"
            value = (values or {}).get(
                (country, period),
                100000 + 1000 * COUNTRIES.index(country)
                if country in COUNTRIES
                else 5000,
            )
            writer.writerow(
                dict(
                    REF_AREA=country,
                    TIME_PERIOD=period,
                    ENERGY_PRODUCT="CRUDEOIL",
                    FLOW_BREAKDOWN="CLOSTLV",
                    UNIT_MEASURE="KBBL",
                    OBS_VALUE=value,
                    ASSESSMENT_CODE=1,
                )
            )
            writer.writerow(
                dict(
                    REF_AREA=country,
                    TIME_PERIOD=period,
                    ENERGY_PRODUCT="CRUDEOIL",
                    FLOW_BREAKDOWN="INDPROD",
                    UNIT_MEASURE="KBBL",
                    OBS_VALUE=1,
                    ASSESSMENT_CODE=1,
                )
            )
    return out.getvalue().encode()


class Archive:
    """A temporary repository root holding snapshots, receipts, a fetch log and web-archive evidence."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        self.captures = []
        self.calendar({})

    def calendar(self, years):
        (self.root / vintages.CALENDAR).write_text(json.dumps(dict(years=years)))

    def local(self, year, content, at, last_modified=None):
        """A collector fetch: snapshot receipt plus fetch-log entry with the server timestamp."""
        capture(
            self.root,
            "jodi",
            f"primary_{year}",
            content,
            f"https://example.test/{year}.csv",
            retrieved_at=at,
        )
        if last_modified:
            sha = self.sha(content)
            vintages.record_fetch(
                self.root,
                "primary",
                year,
                f"https://example.test/{year}.csv",
                sha,
                {"Last-Modified": last_modified},
                at,
                True,
            )

    def archived(self, year, content, at, last_modified):
        """A public web-archive capture; its bytes are held locally like an --import-archive run."""
        capture(
            self.root,
            "jodi",
            f"wayback_primary_{year}",
            content,
            "https://web.archive.test/",
            retrieved_at="2026-10-30T00:00:00+00:00",
        )
        self.captures.append(
            dict(
                kind="primary",
                year=year,
                sha256=self.sha(content),
                archived_at=at,
                server_last_modified=last_modified,
                archive_url="https://web.archive.test/",
            )
        )
        (self.root / vintages.EVIDENCE).write_text(
            json.dumps(dict(captures=self.captures))
        )

    @staticmethod
    def sha(content):
        import hashlib

        return hashlib.sha256(content).hexdigest()

    def older_years(
        self,
        at="2026-10-18T05:40:00+00:00",
        last_modified="Tue, 21 Oct 2025 18:00:00 GMT",
    ):
        for year in range(2019, 2025):
            self.local(year, annual(year), at, last_modified)

    def build(self, now="2026-10-30T00:00:00+00:00"):
        return vintages.build(self.root, now=datetime.fromisoformat(now))


class JodiVintageTests(unittest.TestCase):
    def setUp(self):
        self.archive = Archive()
        self.addCleanup(self.archive.tmp.cleanup)
        self.archive.older_years()
        # September release: data through June 2026, public on the web archive on 4 Oct.
        self.sep_2025, self.sep_2026 = annual(2025), annual(2026, 6)
        self.archive.archived(
            2025,
            self.sep_2025,
            "2026-10-04T15:00:00+00:00",
            "2026-09-22T07:18:00+00:00",
        )
        self.archive.archived(
            2026,
            self.sep_2026,
            "2026-10-04T16:00:00+00:00",
            "2026-09-22T07:18:00+00:00",
        )

    def test_values_never_appear_before_their_proven_availability(self):
        result = self.archive.build()
        [sep] = result["vintages"]
        # The server timestamp (22 Sep) and any calendar date are labels; placement is the last file's archive capture.
        self.assertEqual(sep["available_at"], "2026-10-04T16:00:00+00:00")
        self.assertEqual(sep["available"], "2026-10-05")
        self.assertEqual(sep["server_last_modified"], "2026-09-22T07:18:00+00:00")
        self.assertEqual(sep["period"], "2026-06")
        # Between the two archive captures only the 2025 file was proven, so no basket existed yet.
        self.assertEqual(
            [s["at"] for s in result["skipped"]], ["2026-10-04T15:00:00+00:00"]
        )
        self.assertIn("2026:", result["skipped"][0]["reason"])
        # Nothing is known before the first proof.
        before = self.archive.build(now="2026-10-04T15:59:59+00:00")
        self.assertEqual(before["vintages"], [])
        self.assertIsNone(before["earliest_verified"])

    def test_later_revisions_do_not_overwrite_earlier_vintages(self):
        revised = {(c, "2026-06"): 90000 for c in COUNTRIES}
        oct_2026 = annual(2026, 7, values=revised)
        self.archive.archived(
            2026, oct_2026, "2026-10-20T21:56:00+00:00", "2026-10-20T16:29:00+00:00"
        )
        sep, oct_ = self.archive.build()["vintages"]
        # September's vintage keeps the June value it published; October revises June and adds July.
        self.assertEqual(
            (sep["period"], sep["value"]), ("2026-06", sum(100 + i for i in range(12)))
        )
        self.assertAlmostEqual(sep["change"], 0)
        self.assertEqual((oct_["period"], oct_["previous"]), ("2026-07", 90 * 12))
        self.assertAlmostEqual(
            oct_["change"], sum(100 + i for i in range(12)) - 90 * 12
        )
        self.assertEqual(oct_["revisions"]["revised"], 12)
        self.assertEqual(oct_["revisions"]["added"], 12)
        self.assertEqual(oct_["available_at"], "2026-10-20T21:56:00+00:00")
        self.assertEqual(oct_["available"], "2026-10-21")

    def test_late_country_submissions_never_enter_earlier_baskets(self):
        # A country first reporting in October (with full history) joins only October's basket.
        late = {"NO": range(1, 13)}
        files = {year: annual(year, extra=late) for year in range(2019, 2026)}
        files[2026] = annual(2026, 7, extra={"NO": range(1, 8)})
        for year, content in files.items():
            if year < 2025:
                self.archive.local(
                    year,
                    content,
                    "2026-10-24T04:30:00+00:00",
                    "Wed, 21 Oct 2026 15:00:00 GMT",
                )
        self.archive.local(
            2025,
            files[2025],
            "2026-10-24T04:31:00+00:00",
            "Wed, 21 Oct 2026 15:08:00 GMT",
        )
        self.archive.local(
            2026,
            files[2026],
            "2026-10-24T04:32:00+00:00",
            "Wed, 21 Oct 2026 15:09:00 GMT",
        )
        sep, oct_ = self.archive.build()["vintages"]
        self.assertNotIn("NO", sep["countries"])
        self.assertIn("NO", oct_["countries"])
        self.assertEqual(len(sep["countries"]), 12)
        self.assertEqual(oct_["available_at"], "2026-10-24T04:32:00+00:00")
        self.assertEqual(oct_["evidence"], "local_capture")

    def test_unproven_or_calendar_only_releases_are_excluded(self):
        # A newer file known only by its server timestamp (never captured) is not a vintage, and a scheduled release
        # without a snapshot is listed as unverified rather than filled from today's data.
        self.archive.calendar(
            {
                "2026": dict(
                    status="official",
                    time="12:00",
                    timezone="Europe/London",
                    dates=["2026-08-20", "2026-09-22", "2026-10-21"],
                )
            }
        )
        result = self.archive.build()
        self.assertEqual([v["release"]["id"] for v in result["vintages"]], ["2026-09"])
        self.assertEqual(
            [r["id"] for r in result["unverified_releases"]], ["2026-08", "2026-10"]
        )
        self.assertTrue(
            all(
                r["status"] == "estimated_unverified"
                for r in result["unverified_releases"]
            )
        )

    def test_server_timestamp_alone_needs_a_full_release_cycle_and_a_later_capture(
        self,
    ):
        t = datetime(2026, 10, 4, 16, tzinfo=UTC)
        old = dict(
            sha256="a",
            proven_at=datetime(2026, 10, 18, tzinfo=UTC),
            last_modified=datetime(2025, 10, 21, tzinfo=UTC),
            evidence="local_capture",
        )
        self.assertEqual(vintages.file_at([old], t)[0]["evidence"], "server_dated")
        recent = dict(old, last_modified=datetime(2026, 9, 22, tzinfo=UTC))
        chosen, reason = vintages.file_at([recent], t)
        self.assertIsNone(chosen)
        self.assertIn("not captured", reason)
        self.assertEqual(
            vintages.file_at([recent], datetime(2026, 9, 1, tzinfo=UTC)),
            (None, vintages.NOT_KNOWN),
        )

    def test_api_attaches_vintages_to_the_default_crude_basket_only(self):
        from backend.analytics.inventory_intel.api import jodi_vintages

        root = self.archive.root
        self.assertFalse(jodi_vintages(root, "crude", 5, None)["available"])
        (root / vintages.OUTPUT).parent.mkdir(parents=True)
        (root / vintages.OUTPUT).write_text(json.dumps(self.archive.build()))
        attached = jodi_vintages(root, "crude", 5, None)
        self.assertEqual([v["period"] for v in attached["vintages"]], ["2026-06"])
        # Other products, windows or end months are not the basket the vintages were built for.
        for args in (
            ("products", 5, None),
            ("crude", 10, None),
            ("crude", 5, "2026-05"),
        ):
            self.assertIsNone(jodi_vintages(root, *args))

    def test_fetch_log_is_append_only(self):
        for at in ("2026-11-19T13:00:00+00:00", "2026-11-20T13:00:00+00:00"):
            vintages.record_fetch(
                self.archive.root,
                "primary",
                2026,
                "u",
                "abc",
                {"Last-Modified": "Thu, 19 Nov 2026 12:05:00 GMT", "ETag": '"1"'},
                at,
                False,
            )
        lines = [
            json.loads(l)
            for l in (self.archive.root / vintages.FETCH_LOG).read_text().splitlines()
        ]
        # setUp's six older-year fetches stay ahead of the two new ones.
        self.assertEqual(
            [l["fetched_at"] for l in lines],
            ["2026-10-18T05:40:00+00:00"] * 6
            + ["2026-11-19T13:00:00+00:00", "2026-11-20T13:00:00+00:00"],
        )
        self.assertEqual(lines[-2]["last_modified"], "2026-11-19T12:05:00+00:00")


if __name__ == "__main__":
    unittest.main()
