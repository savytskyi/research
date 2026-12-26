import copy
import gzip
import json
import re
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

from backend.markets.energy.shipping import PortWatchProvider, ShippingAccessUnavailable
from backend.collectors.monitoring import portwatch_global as g
from backend.collectors.monitoring.portwatch import CATALOG
from backend.common.common import ROOT

from tests.synthetic_portwatch import (
    CATALOG as FIXTURE_CATALOG,
    PORTS,
    event,
    global_catalog,
    port_attributes,
)

END = date.today() - timedelta(days=5)
DAYS = 400


class Response:
    def __init__(self, url, body):
        self.url, self.status_code, self.headers = url, 200, {}
        self.content = json.dumps(body, sort_keys=True).encode()

    def json(self):
        return json.loads(self.content)


class FakeArcGIS:
    """Serves synthetic catalog/layer metadata and observations through ArcGIS query semantics."""

    def __init__(self, *, days=DAYS):
        self.catalog = global_catalog()
        self.rows = {item: [] for item in self.catalog}
        self.calls, self.queries = [], []
        registry = [port_attributes(port) for port in PORTS]
        self.rows["acc668d199d1472abaaf2467133d4ca4"] = [
            dict(r, ObjectId=i + 1) for i, r in enumerate(registry)
        ]
        self.rows["fa9a5800b0ee4855af8b2944ab1e07af"] = [
            dict(portid="chokepoint6", portname="Strait of Hormuz", ObjectId=1),
            dict(portid="chokepoint4", portname="Bab el-Mandeb Strait", ObjectId=2),
        ]
        events = [event(101, "OT", "chokepoint6", 1), event(102, "TC", "port482", 2)]
        self.rows["d9b37bf4b2104c85aebdcc0c1d8a2ab7"] = events
        names = {r["portid"]: r for r in registry}
        for n, pid in enumerate(("port1091", "port526", "port2164", "port482")):
            for d in range(days):
                day = END - timedelta(days=days - 1 - d)
                calls = {
                    c: (n + d) % 3
                    for c in ("container", "dry_bulk", "general_cargo", "roro")
                }
                tanker = 2 + (d % 5) + n
                row = dict(
                    date=day.isoformat(),
                    year=day.year,
                    month=day.month,
                    day=day.day,
                    portid=pid,
                    portname=names[pid]["portname"],
                    country=names[pid]["country"],
                    ISO3=names[pid]["ISO3"],
                )
                for base, scale in (
                    ("portcalls", 1),
                    ("import", 1000.5),
                    ("export", 2000.25),
                ):
                    parts = {c: v * scale for c, v in calls.items()}
                    for c, v in parts.items():
                        row[f"{base}_{c}"] = v
                    row[f"{base}_cargo"] = sum(parts.values())
                    row[f"{base}_tanker"] = tanker * scale
                    row[base] = row[f"{base}_cargo"] + row[f"{base}_tanker"]
                self.add("83b1bbc7b3354c5fb1f40673bb8f852e", row)
        for n, (pid, name) in enumerate(
            (
                ("chokepoint6", "Strait of Hormuz"),
                ("chokepoint4", "Bab el-Mandeb Strait"),
            )
        ):
            for d in range(days):
                day = END - timedelta(days=days - 1 - d)
                row = dict(
                    date=day.isoformat(),
                    year=day.year,
                    month=day.month,
                    day=day.day,
                    portid=pid,
                    portname=name,
                )
                for base in ("n", "capacity"):
                    scale = 1 if base == "n" else 50000
                    parts = {
                        c: (d + n) % 4 * scale
                        for c in ("container", "dry_bulk", "general_cargo", "roro")
                    }
                    for c, v in parts.items():
                        row[f"{base}_{c}"] = v
                    row[f"{base}_cargo"] = sum(parts.values())
                    row[f"{base}_tanker"] = (10 + d % 7) * scale
                    row["n_total" if base == "n" else "capacity"] = (
                        row[f"{base}_cargo"] + row[f"{base}_tanker"]
                    )
                self.add("3da2b9ca97684916b75c4013f95d18ab", row)

    def add(self, item, row):
        rows = self.rows[item]
        rows.append(dict(row, ObjectId=len(rows) + 1))

    def edit(self, item):
        self.catalog[item]["layer"]["editingInfo"]["dataLastEditDate"] += 1000

    def __call__(self, url, params=None, timeout=None):
        self.calls.append(url)
        params = params or {}
        if url.startswith(CATALOG):
            return Response(url, self.catalog[url[len(CATALOG) :]]["item"])
        for item, entry in self.catalog.items():
            service = entry["item"]["properties"]["url"]
            if url == service:
                return Response(url, entry["service"])
            if url == service + "/0":
                return Response(url, entry["layer"])
            if url == service + "/0/query":
                rows = [r for r in self.rows[item] if self.match(r, params["where"])]
                if params.get("returnCountOnly"):
                    return Response(url, {"count": len(rows)})
                rows.sort(key=lambda r: r["ObjectId"])
                start, size = params.get("resultOffset", 0), params["resultRecordCount"]
                self.queries.append(f"{params['where']} offset={start}")
                return Response(
                    url + f"?where={params['where']}&offset={start}",
                    {
                        "features": [
                            {"attributes": r} for r in rows[start : start + size]
                        ]
                    },
                )
        raise AssertionError("Unexpected URL " + url)

    @staticmethod
    def match(row, where):
        after = re.fullmatch(r"\((.*)\) AND ObjectId > (\d+)", where)
        if after:
            return row["ObjectId"] > int(after.group(2)) and FakeArcGIS.match(
                row, after.group(1)
            )
        if where == "1=1":
            return True
        ids = re.search(r"portid IN \(([^)]*)\)", where).group(1)
        if row["portid"] not in {i.strip("'") for i in ids.split(",")}:
            return False
        since = re.search(r"date >= DATE '([0-9-]+)'", where)
        return not since or row["date"] >= since.group(1)


def synthetic_config():
    config = dict(
        catalog=FIXTURE_CATALOG.copy(),
        ports=copy.deepcopy(PORTS),
        regions={"persian_gulf": "Gulf", "taiwan": "Taiwan"},
        revision_days=30,
        provisional_days=3,
        freshness_days=7,
        keep_generations=4,
        batch_size=25,
        backfill_batch_size=2,
        full_reconcile_days=30,
        max_withdrawn_share=0.3,
        request_pause_seconds=0,
    )
    config["chokepoints"] = [
        dict(chokepoint_id="chokepoint6", name="Strait of Hormuz"),
        dict(chokepoint_id="chokepoint4", name="Bab el-Mandeb Strait"),
    ]
    config["groups"] = [
        dict(
            id="custom:gulf",
            name="Gulf exporters",
            members=["port1091", "port526", "port2164"],
        )
    ]
    config["revision_days"] = 30
    config["request_pause_seconds"] = 0
    return config


class PortWatchGlobalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config/portwatch_usage.json").write_text(
            json.dumps(
                {
                    "basis": "written_permission",
                    "written_permission": True,
                    "permission_reference": "OFFLINE TEST ONLY",
                    "decided_on": "2026-10-10",
                }
            )
        )
        shutil.copy(ROOT / "config/countries.json", self.root / "config/countries.json")
        self.config = synthetic_config()
        self.api = FakeArcGIS()

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, config=None, **kwargs):
        client = g.GlobalClient(self.root, fetch=self.api)
        with patch("builtins.print"):
            return g.sync(self.root, config or self.config, client=client, **kwargs)

    def series(self, manifest, dataset, entity):
        entry = manifest["files"]["series"][dataset][entity]
        return pd.read_csv(self.root / entry["path"], keep_default_na=False, dtype=str)

    def snapshot(self, manifest):
        return json.loads(
            (self.root / manifest["files"]["snapshot"]["path"]).read_text()
        )

    def test_first_sync_publishes_validated_generation(self):
        manifest = self.sync()
        self.assertEqual(
            {d: s["status"] for d, s in manifest["datasets"].items()},
            dict(ports="ok", chokepoints="ok", disruptions="ok"),
        )
        self.assertEqual(
            manifest["dataset_dates"]["ports"]["last_date"], END.isoformat()
        )
        report = g.validate_committed(self.root, self.config)
        self.assertTrue((report["status"] == "ok").all())
        hormuz = self.series(manifest, "chokepoints", "chokepoint6")
        self.assertEqual(len(hormuz), DAYS)
        # 7-day average needs seven calendar days; the first six are blank.
        self.assertEqual(hormuz["n_tanker_7d"].iloc[:6].tolist(), [""] * 6)
        expected = pd.to_numeric(hormuz["n_tanker"]).iloc[:7].mean()
        self.assertAlmostEqual(float(hormuz["n_tanker_7d"].iloc[6]), round(expected, 3))
        # YoY compares with the 7-day average 364 days earlier (same weekday).
        last = hormuz.iloc[-1]
        prior = pd.to_numeric(hormuz["n_tanker_7d"].replace("", None)).iloc[-365]
        self.assertAlmostEqual(float(last["n_tanker_7d_prior_year"]), prior)
        self.assertEqual(hormuz["provisional"].iloc[-1], "True")
        health = json.loads(
            (self.root / "state/portwatch_global_health.json").read_text()
        )
        self.assertEqual(health["poll_status"], "ok")
        self.assertEqual(health["freshness_status"], "fresh")
        self.assertIn(
            "portwatch_global",
            (self.root / "reports/fast_source_freshness.csv").read_text(),
        )

    def test_keyset_pagination_spans_pages_without_offsets(self):
        config = dict(
            self.config, backfill_batch_size=4
        )  # 1,600 rows: two 1,000-row pages.
        manifest = self.sync(config)
        self.assertEqual(len(g.read_ledger(self.root, manifest, "ports")), 4 * DAYS)
        self.assertTrue(any("ObjectId >" in url for url in self.api.queries))
        self.assertFalse(
            any(
                "offset=" in url and not url.endswith("offset=0")
                for url in self.api.queries
            )
        )
        g.validate_committed(self.root, config)

    def test_lagging_entity_resumes_without_losing_the_gap(self):
        item = "83b1bbc7b3354c5fb1f40673bb8f852e"
        cutoff = (END - timedelta(days=100)).isoformat()
        held = [
            r
            for r in self.api.rows[item]
            if r["portid"] == "port2164" and r["date"] > cutoff
        ]
        self.api.rows[item] = [r for r in self.api.rows[item] if r not in held]
        self.sync()
        self.api.rows[item].extend(held)  # The port reports again, 100 days later.
        self.api.edit(item)
        manifest = self.sync()
        kharg = self.series(manifest, "ports", "port2164")
        self.assertEqual((kharg["observed"] == "True").sum(), DAYS)
        g.validate_committed(self.root, self.config)

    def test_derived_outputs_follow_derivation_inputs_without_new_data(self):
        self.sync()
        names = json.loads((self.root / "config/countries.json").read_text())
        next(c for c in names["countries"] if c["iso3"] == "IRN")["display_name"] = (
            "Iran (renamed)"
        )
        (self.root / "config/countries.json").write_text(json.dumps(names))
        manifest = self.sync()  # No new observations, but group labels changed.
        g.validate_committed(self.root, self.config)
        labels = {x["group_id"]: x["name"] for x in self.snapshot(manifest)["groups"]}
        self.assertTrue(labels["country:IRN"].startswith("Iran (renamed)"))

    def test_removed_entities_are_not_published(self):
        self.sync()
        config = copy.deepcopy(self.config)
        config["ports"] = [p for p in config["ports"] if p["port_id"] != "port482"]
        manifest = self.sync(config)
        self.assertNotIn("port482", manifest["files"]["series"]["ports"])
        g.validate_committed(self.root, config)

    def test_periodic_full_reconcile_catches_old_revisions(self):
        self.sync()
        item = "83b1bbc7b3354c5fb1f40673bb8f852e"
        old = next(
            r
            for r in self.api.rows[item]
            if r["portid"] == "port1091"
            and r["date"] == (END - timedelta(days=200)).isoformat()
        )
        old["portcalls_tanker"] += 1
        old["portcalls"] += 1
        self.api.edit(item)
        manifest = (
            self.sync()
        )  # Inside the reconcile interval: only the trailing window.
        self.assertEqual(manifest["datasets"]["ports"]["new_revisions"], 0)
        current = json.loads((self.root / g.CLEAN / "current.json").read_text())
        for dataset in ("ports", "chokepoints"):
            current["datasets"][dataset]["last_full_at"] = "2000-01-01T00:00:00+00:00"
        (self.root / g.CLEAN / "current.json").write_text(json.dumps(current))
        manifest = self.sync()
        self.assertEqual(manifest["datasets"]["ports"]["new_revisions"], 1)
        self.assertIn("full history", manifest["datasets"]["ports"]["detail"])
        self.assertGreater(manifest["datasets"]["ports"]["last_full_at"], "2026")
        g.validate_committed(self.root, self.config)

    def test_unchanged_resync_reuses_outputs_and_only_fetches_window(self):
        first = self.sync()
        self.api.calls.clear()
        second = self.sync()
        self.assertEqual(second["files"], first["files"])
        self.assertEqual(second["ledger"], first["ledger"])
        self.assertEqual({s["new_revisions"] for s in second["datasets"].values()}, {0})
        self.assertIn(
            f"rows fetched from {(END - timedelta(days=29)).isoformat()}",
            second["datasets"]["ports"]["detail"],
        )

    def test_revision_and_withdrawal_append_to_ledger(self):
        self.sync()
        item = "83b1bbc7b3354c5fb1f40673bb8f852e"
        target = next(
            r
            for r in self.api.rows[item]
            if r["portid"] == "port526" and r["date"] == END.isoformat()
        )
        target["export_tanker"] += 1000
        target["export"] += 1000
        dropped = (END - timedelta(days=3)).isoformat()
        self.api.rows[item] = [
            r
            for r in self.api.rows[item]
            if not (r["portid"] == "port2164" and r["date"] == dropped)
        ]
        self.api.edit(item)
        manifest = self.sync()
        ledger = g.read_ledger(self.root, manifest, "ports")
        revised = ledger[ledger["revision_status"] == "revised"]
        withdrawn = ledger[ledger["revision_status"] == "withdrawn"]
        self.assertEqual(revised["record_id"].tolist(), [f"port526:{END.isoformat()}"])
        self.assertEqual(withdrawn["record_id"].tolist(), [f"port2164:{dropped}"])
        g.validate_ledger("ports", ledger)
        g.validate_committed(self.root, self.config)
        kharg = self.series(manifest, "ports", "port2164")
        self.assertEqual(
            kharg.loc[kharg["date"] == dropped, "observed"].item(), "False"
        )
        cov = {r["entity_id"]: r for r in self.snapshot(manifest)["entities"]}
        self.assertEqual(cov["port2164"]["status"], "gaps")
        self.assertEqual(cov["port526"]["revised_values"], 1)

    def test_group_sum_is_blank_when_a_member_has_not_reported(self):
        item = "83b1bbc7b3354c5fb1f40673bb8f852e"
        self.api.rows[item] = [
            r
            for r in self.api.rows[item]
            if not (r["portid"] == "port2164" and r["date"] == END.isoformat())
        ]
        manifest = self.sync()
        group = self.series(manifest, "groups", "custom:gulf")
        last = group.iloc[-1]
        self.assertEqual(
            (last["members_expected"], last["members_reporting"], last["complete"]),
            ("3", "2", "False"),
        )
        self.assertEqual(last["portcalls_tanker"], "")
        before = group.iloc[-2]
        rows = [
            r
            for r in self.api.rows[item]
            if r["date"] == before["date"]
            and r["portid"] in ("port1091", "port526", "port2164")
        ]
        self.assertEqual(
            float(before["export_tanker"]), sum(r["export_tanker"] for r in rows)
        )
        summary = {x["group_id"]: x for x in self.snapshot(manifest)["groups"]}
        self.assertEqual(summary["custom:gulf"]["last_complete_date"], before["date"])
        cov = {r["entity_id"]: r for r in self.snapshot(manifest)["entities"]}
        self.assertEqual(
            (cov["port2164"]["status"], cov["port2164"]["lag_days"]), ("lagging", 1)
        )

    def test_registry_mismatch_is_isolated_and_reported(self):
        registry = self.api.rows["acc668d199d1472abaaf2467133d4ca4"]
        next(r for r in registry if r["portid"] == "port482")["portname"] = "Renamed"
        manifest = self.sync()
        self.assertEqual(manifest["datasets"]["ports"]["status"], "partial")
        self.assertIn("port482", manifest["datasets"]["ports"]["registry_mismatches"])
        cov = {r["entity_id"]: r for r in self.snapshot(manifest)["entities"]}
        self.assertEqual(cov["port482"]["status"], "registry_mismatch")
        self.assertEqual(cov["port1091"]["status"], "ok")
        health = json.loads(
            (self.root / "state/portwatch_global_health.json").read_text()
        )
        self.assertEqual(health["poll_status"], "partial")
        self.assertFalse(g.incomplete_collection(manifest["datasets"]))

    def test_failed_dataset_keeps_prior_data_and_mass_withdrawal_is_refused(self):
        first = self.sync()
        health_path = self.root / "state/portwatch_global_health.json"
        previous_success = json.loads(health_path.read_text())["last_success_at"]
        item = "3da2b9ca97684916b75c4013f95d18ab"
        upstream_rows = self.api.rows[item]
        self.api.rows[item] = [
            r
            for r in self.api.rows[item]
            if r["date"] < (END - timedelta(days=20)).isoformat()
        ]
        self.api.edit(item)
        manifest = self.sync()
        self.assertEqual(manifest["datasets"]["chokepoints"]["status"], "failed")
        self.assertIn(
            "refusing to withdraw", manifest["datasets"]["chokepoints"]["detail"]
        )
        self.assertEqual(
            manifest["ledger"]["chokepoints"], first["ledger"]["chokepoints"]
        )
        self.assertEqual(manifest["datasets"]["ports"]["status"], "ok")
        self.assertEqual(
            manifest["dataset_dates"]["chokepoints"]["last_date"], END.isoformat()
        )
        g.validate_committed(self.root, self.config)
        self.assertNotEqual(manifest["generation"], first["generation"])
        health = json.loads(health_path.read_text())
        self.assertEqual(health["last_success_at"], previous_success)
        self.assertEqual(health["latest_available_at"], manifest["committed_at"])
        self.assertEqual(health["freshness_status"], "fresh")
        self.assertTrue(g.incomplete_collection(manifest["datasets"]))

        self.api.rows[item] = upstream_rows
        self.api.edit(item)
        recovered = self.sync()
        self.assertFalse(g.incomplete_collection(recovered["datasets"]))
        self.assertEqual(json.loads(health_path.read_text())["poll_status"], "ok")

    def test_invalid_values_fail_only_that_dataset(self):
        row = self.api.rows["83b1bbc7b3354c5fb1f40673bb8f852e"][5]
        row["portcalls_tanker"] = -1
        manifest = self.sync()
        self.assertEqual(manifest["datasets"]["ports"]["status"], "failed")
        self.assertIn("Invalid metric value", manifest["datasets"]["ports"]["detail"])
        self.assertEqual(manifest["datasets"]["chokepoints"]["status"], "ok")

    def test_category_sum_mismatch_is_flagged_not_dropped(self):
        row = self.api.rows["83b1bbc7b3354c5fb1f40673bb8f852e"][10]
        row["portcalls"] += 3
        manifest = self.sync()
        series = self.series(manifest, "ports", row["portid"])
        self.assertEqual(
            series.loc[series["date"] == row["date"], "quality_flag"].item(),
            "category_sum_mismatch",
        )

    def test_disruptions_link_monitored_assets_and_track_revisions(self):
        manifest = self.sync()
        events = pd.read_csv(
            self.root / manifest["files"]["disruptions"]["path"],
            keep_default_na=False,
            dtype=str,
        ).set_index("event_id")
        self.assertEqual(events.loc["101", "monitored_chokepoints"], "chokepoint6")
        self.assertEqual(
            events.loc["101", "to_at"], ""
        )  # Open-ended: ongoing, not "ended".
        self.assertEqual(events.loc["102", "monitored_ports"], "port482")
        self.assertEqual(events.loc["102", "event_type_label"], "Tropical cyclone")
        item = "d9b37bf4b2104c85aebdcc0c1d8a2ab7"
        self.api.rows[item][0]["todate"] = (
            self.api.rows[item][0]["fromdate"] + 86_400_000
        )
        self.api.edit(item)
        manifest = self.sync()
        ledger = g.read_ledger(self.root, manifest, "disruptions")
        self.assertEqual(ledger["revision_status"].tolist().count("revised"), 1)
        g.validate_committed(self.root, self.config)

    def test_tampered_objects_and_raw_payloads_fail_validation(self):
        manifest = self.sync()
        entry = manifest["files"]["series"]["ports"]["port1091"]
        path = self.root / entry["path"]
        original = path.read_bytes()
        path.write_bytes(original + b"x")
        with self.assertRaisesRegex(ValueError, "checksum"):
            g.validate_committed(self.root, self.config)
        path.write_bytes(original)
        cited = g.read_ledger(self.root, manifest, "ports")["raw_path"].iloc[0]
        raw = self.root / cited
        raw.write_bytes(gzip.compress(b'{"features": []}'))
        with self.assertRaises(ValueError):
            g.validate_committed(self.root, self.config)

    def test_access_requires_recorded_usage_and_makes_no_request(self):
        (self.root / "config/portwatch_usage.json").unlink()
        fetch = Mock(side_effect=AssertionError("Network must not be called"))
        with patch("builtins.print"):
            result = g.sync(
                self.root, self.config, client=g.GlobalClient(self.root, fetch=fetch)
            )
        self.assertEqual(result.state, "permission_required")
        fetch.assert_not_called()
        self.assertFalse((self.root / g.CLEAN / "current.json").exists())
        self.assertEqual(
            PortWatchProvider(self.root).status().state, "permission_required"
        )
        with self.assertRaises(ShippingAccessUnavailable):
            PortWatchProvider(self.root).require_access()

    def test_history_only_grant_cannot_refresh_committed_series(self):
        self.sync()
        path = self.root / "config/portwatch_usage.json"
        grant = json.loads(path.read_text())
        grant["basis"] = "history_only"
        path.write_text(json.dumps(grant))
        provider = PortWatchProvider(self.root)
        self.assertTrue(provider.history(("port1091",), END, END))
        self.assertEqual(provider.status().state, "permission_required")
        fetch = Mock()
        result = g.sync(
            self.root, self.config, client=g.GlobalClient(self.root, fetch=fetch)
        )
        self.assertEqual(result.state, "permission_required")
        fetch.assert_not_called()
        grant["permission_reference"] = " "
        path.write_text(json.dumps(grant))
        with self.assertRaises(ShippingAccessUnavailable):
            provider.history(("port1091",), END, END)

    def test_provider_history_reads_committed_series(self):
        self.sync()
        provider = PortWatchProvider(self.root)
        self.assertEqual(provider.status().state, "available")
        rows = provider.history(
            ("chokepoint6", "port1091"), END - timedelta(days=1), END
        )
        kinds = {(o.location_id, o.location_kind) for o in rows}
        self.assertEqual(kinds, {("chokepoint6", "chokepoint"), ("port1091", "port")})
        self.assertEqual(len(rows), 2 * (len(g.CHOKEPOINT_FIELDS) + len(g.PORT_FIELDS)))
        with self.assertRaises(ValueError):
            provider.history(("port9999",), END, END)

    def test_pruning_keeps_configured_generations(self):
        self.sync()
        item = "83b1bbc7b3354c5fb1f40673bb8f852e"
        for n in range(3):
            self.api.rows[item][-1]["portcalls_tanker"] += 1
            self.api.rows[item][-1]["portcalls"] += 1
            self.api.edit(item)
            manifest = self.sync()
        generations = list((self.root / g.CLEAN / "generations").glob("*.json"))
        self.assertEqual(len(generations), self.config["keep_generations"])
        g.validate_committed(self.root, self.config)
        self.assertTrue((self.root / manifest["files"]["snapshot"]["path"]).exists())


class FlakyArcGISTests(PortWatchGlobalTests.__base__):
    """The live service intermittently rejects valid queries with an ArcGIS 400 body; the same query then succeeds."""

    def setUp(self):
        PortWatchGlobalTests.setUp(self)

    def tearDown(self):
        PortWatchGlobalTests.tearDown(self)

    def flaky(self, failures, code=400):
        api, state = FakeArcGIS(), {"left": failures}

        def fetch(url, params=None, timeout=None):
            if (params or {}).get("returnCountOnly") and state["left"]:
                state["left"] -= 1
                return Response(
                    url,
                    {
                        "error": {
                            "code": code,
                            "message": "",
                            "details": [
                                "Unable to perform query. Please check your parameters."
                            ],
                        }
                    },
                )
            return api(url, params, timeout)

        return fetch

    def test_transient_query_error_is_retried_with_backoff(self):
        waits = []
        client = g.GlobalClient(
            self.root, fetch=self.flaky(2), sleep=waits.append, jitter=lambda a, b: b
        )
        with patch("builtins.print"):
            manifest = g.sync(self.root, self.config, client=client)
        self.assertEqual(manifest["datasets"]["chokepoints"]["status"], "ok")
        self.assertEqual(waits, [5 * 1.5, 10 * 1.5])

    def test_failed_full_reconcile_still_collects_the_trailing_window(self):
        """2026-11-17: the due full-history reconcile kept failing on deep keyset pages, so no new port days landed."""
        PortWatchGlobalTests.sync(self)
        item = "83b1bbc7b3354c5fb1f40673bb8f852e"
        day = END + timedelta(days=1)
        last = next(
            r for r in reversed(self.api.rows[item]) if r["portid"] == "port1091"
        )
        self.api.add(
            item,
            dict(
                last, date=day.isoformat(), year=day.year, month=day.month, day=day.day
            ),
        )
        self.api.edit(item)
        current = json.loads((self.root / g.CLEAN / "current.json").read_text())
        current["datasets"]["ports"]["last_full_at"] = "2000-01-01T00:00:00+00:00"
        (self.root / g.CLEAN / "current.json").write_text(json.dumps(current))

        def fetch(url, params=None, timeout=None):
            where = (params or {}).get("where", "")
            if url.endswith("/query") and "ObjectId >" in where:
                return Response(
                    url,
                    {
                        "error": {
                            "code": 400,
                            "message": "Cannot perform query. Invalid query parameters.",
                        }
                    },
                )
            return self.api(url, params, timeout)

        # Keyset pages only exist in full-history batches large enough to need a second page.
        config = dict(self.config, backfill_batch_size=4)
        client = g.GlobalClient(self.root, fetch=fetch, sleep=lambda s: None)
        with patch("builtins.print"):
            manifest = g.sync(self.root, config, client=client)
        ports = manifest["datasets"]["ports"]
        self.assertEqual(ports["status"], "partial")
        self.assertIn("full reconcile deferred", ports["detail"])
        self.assertTrue(g.incomplete_collection(manifest["datasets"]))
        self.assertEqual(
            ports["last_full_at"], "2000-01-01T00:00:00+00:00"
        )  # retried next run
        self.assertEqual(
            manifest["dataset_dates"]["ports"]["last_date"], day.isoformat()
        )
        self.assertEqual(manifest["datasets"]["chokepoints"]["status"], "ok")
        g.validate_committed(self.root, config)
        # A healthy service completes the reconcile on the next run.
        manifest = PortWatchGlobalTests.sync(self, config)
        self.assertEqual(manifest["datasets"]["ports"]["status"], "ok")
        self.assertGreater(manifest["datasets"]["ports"]["last_full_at"], "2026")

    def test_publisher_update_during_reconciliation_still_collects_current_window(self):
        PortWatchGlobalTests.sync(self)
        current_path = self.root / g.CLEAN / "current.json"
        current = json.loads(current_path.read_text())
        old_full = "2000-01-01T00:00:00+00:00"
        current["datasets"]["chokepoints"]["last_full_at"] = old_full
        current_path.write_text(json.dumps(current))

        daily = g.fetch_daily
        attempts = []

        def fetch_daily(client, spec, config, entities, current, today, full=False):
            if spec.name == "chokepoints":
                attempts.append(full)
                if full:
                    raise g.SourceChangedDuringDownload(
                        "Source changed during download"
                    )
            return daily(client, spec, config, entities, current, today, full)

        with patch.object(g, "fetch_daily", side_effect=fetch_daily):
            manifest = PortWatchGlobalTests.sync(self)
        self.assertEqual(attempts, [True, False])
        chokepoints = manifest["datasets"]["chokepoints"]
        self.assertEqual(chokepoints["status"], "partial")
        self.assertEqual(chokepoints["last_full_at"], old_full)
        self.assertIn("Source changed during download", chokepoints["detail"])

    def test_publisher_update_retries_scheduled_trailing_window_once(self):
        PortWatchGlobalTests.sync(self)
        daily = g.fetch_daily
        attempts = []

        def fetch_daily(client, spec, config, entities, current, today, full=False):
            if spec.name == "chokepoints":
                attempts.append(full)
                if len(attempts) == 1:
                    raise g.SourceChangedDuringDownload(
                        "Source changed during download"
                    )
            return daily(client, spec, config, entities, current, today, full)

        with patch.object(g, "fetch_daily", side_effect=fetch_daily):
            manifest = PortWatchGlobalTests.sync(self)
        self.assertEqual(attempts, [False, False])
        self.assertEqual(manifest["datasets"]["chokepoints"]["status"], "ok")

    def test_persistent_query_error_fails_only_after_bounded_attempts(self):
        calls = []
        fetch = self.flaky(99)

        def counted(url, params=None, timeout=None):
            if (params or {}).get("returnCountOnly"):
                calls.append(1)
            return fetch(url, params, timeout)

        client = g.GlobalClient(self.root, fetch=counted, sleep=lambda s: None)
        with self.assertRaises(g.ArcGISQueryError):
            client.request(
                client.layer(self.config["catalog"]["chokepoints_daily"])[0] + "/query",
                where="1=1",
                returnCountOnly="true",
            )
        self.assertEqual(len(calls), g.GlobalClient.ARCGIS_ATTEMPTS)
        # Errors outside the transient set are not retried.
        calls.clear()
        client = g.GlobalClient(
            self.root,
            fetch=lambda u, params=None, timeout=None: (
                calls.append(1),
                Response(u, {"error": {"code": 403}}),
            )[1],
            sleep=lambda s: None,
        )
        with self.assertRaises(ValueError):
            client.request(CATALOG + "x")
        self.assertEqual(len(calls), 1)


class RollingFeatureTests(unittest.TestCase):
    """Hormuz panel means: published zeros are counts, absent days are gaps, provisional days are kept as published."""

    def frame(self, days, skip=(), zero=()):
        start = date(2026, 9, 1)
        rows = []
        for i in range(days):
            day = (start + timedelta(days=i)).isoformat()
            if day in skip:
                continue
            rows.append(
                dict(
                    entity_id="chokepoint6", date=day, n_tanker=0 if day in zero else 2
                )
            )
        return pd.DataFrame(rows), (start + timedelta(days=days - 1)).isoformat()

    def test_zero_is_a_count_and_missing_day_withholds_the_window(self):
        frame, last = self.frame(48, zero={"2026-10-17"})
        out = g.add_features(frame, ["n_tanker"], last, 14).set_index("date")
        self.assertAlmostEqual(out.loc["2026-10-18", "n_tanker_7d"], round(12 / 7, 3))
        self.assertAlmostEqual(out.loc["2026-10-18", "n_tanker_30d"], round(58 / 30, 3))
        self.assertAlmostEqual(out.loc["2026-10-16", "n_tanker_7d"], 2.0)
        frame, last = self.frame(55, skip={"2026-10-15"})
        out = g.add_features(frame, ["n_tanker"], last, 14).set_index("date")
        self.assertFalse(out.loc["2026-10-15", "observed"])
        self.assertTrue(pd.isna(out.loc["2026-10-15", "n_tanker"]))  # not filled with 0
        for day in (
            "2026-10-15",
            "2026-10-18",
            "2026-10-21",
        ):  # every 7-day window touching the gap
            self.assertTrue(pd.isna(out.loc[day, "n_tanker_7d"]), day)
        self.assertAlmostEqual(out.loc["2026-10-22", "n_tanker_7d"], 2.0)
        self.assertTrue(pd.isna(out.loc["2026-10-18", "n_tanker_30d"]))

    def test_provisional_tail_is_flagged_not_changed(self):
        frame, last = self.frame(30)
        out = g.add_features(frame, ["n_tanker"], last, 14).set_index("date")
        self.assertEqual(last, "2026-09-30")
        self.assertFalse(out.loc["2026-09-16", "provisional"])
        self.assertTrue(out.loc["2026-09-17", "provisional"])
        self.assertEqual(out["n_tanker"].tolist(), [2] * 30)


if __name__ == "__main__":
    unittest.main()
