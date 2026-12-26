import gzip
import json
import tempfile
import unittest
import unittest.mock
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.analytics.assessment.storage import Store, canonical, sha256


def rows(n, age=1, changed=None):
    out = []
    for i in range(n):
        row = dict(
            id=f"series-{i:05d}",
            title=f"Series {i}",
            value=i * 1.5,
            age_days=age + i % 3,
            last_success_at=f"2026-11-0{1 + age % 9}T00:00:00+00:00",
            nested={"a": [i, None, "x"]},
        )
        if i % 7 == 0:
            del row["last_success_at"]
        if changed is not None and i == changed:
            row["value"] = -1
        out.append(row)
    return out


def query(root, sql, params=None):
    import backend.storage as storage

    with storage.for_root(root).read("research") as con:
        return con.execute(sql, params or []).fetchall()


def blobs(root):
    """Committed blob ids (the store is flushed first)."""
    return {r[0] for r in query(root, "SELECT sha256 FROM assessment_store.blobs")}


def files(root):
    return [p for p in Path(root).rglob("*") if p.is_file() and "oil_market" in p.parts]


class StorageTests(unittest.TestCase):
    def test_round_trip_is_byte_exact(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            value = dict(
                audit=rows(1000),
                big={f"k{i}": {"sha256": f"{i:064x}", "n": i} for i in range(3000)},
                plain=list(range(500)),
                text="ü ",
                floats=[1e-05, 1e16, -0.0, 0.1 + 0.2],
                small={"b": 1, "a": [2]},
            )
            sha = store.put_value(value)
            self.assertEqual(sha, sha256(canonical(value)))
            self.assertEqual(
                store.get_bytes(sha), canonical(value)
            )  # readable before it is committed
            store.flush()
            self.assertEqual(
                Store(directory).get_value(sha), json.loads(canonical(value))
            )
            self.assertEqual(
                files(directory), [], "no filesystem blobs or refs are written"
            )

    def test_verbatim_slice_preserves_canonical_identity_and_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            value = dict(rows=rows(200), label="customs")
            expected = canonical(value)
            sha = store.put_value(value, compact=False)
            self.assertEqual(sha, sha256(expected))
            store.flush()
            prior = blobs(directory)

            reopened = Store(directory)
            self.assertEqual(reopened.get_bytes(sha), expected)
            self.assertEqual(reopened.put_value(value), sha)
            reopened.flush()
            self.assertEqual(blobs(directory), prior)

    def test_volatile_fields_and_one_changed_row_reuse_stable_chunks(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            store.put_value(rows(5000, age=1))
            store.flush()
            first = blobs(directory)
            store.put_value(rows(5000, age=2))
            store.flush()  # every row's age_days/last_success_at changed
            second = blobs(directory)
            self.assertEqual(
                len(second - first), 1, "only the volatile column blob is new"
            )
            store.put_value(rows(5000, age=2, changed=2500))
            store.flush()
            self.assertEqual(
                len(blobs(directory) - second), 1, "one changed row rewrites one chunk"
            )

    def test_inserted_row_does_not_shift_every_chunk(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            base = rows(5000)
            store.put_value(base)
            store.flush()
            before = blobs(directory)
            store.put_value(base[:10] + [dict(id="inserted", value=0)] + base[10:])
            store.flush()
            self.assertLessEqual(len(blobs(directory) - before), 2)

    def test_identical_content_is_stored_once(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            store.put_value(rows(300))
            store.flush()
            count = query(directory, "SELECT COUNT(*) FROM assessment_store.blobs")[0][
                0
            ]
            fresh = Store(directory)
            fresh.put_value(rows(300))
            fresh.put_value(rows(300))
            fresh.flush()
            self.assertEqual(
                query(directory, "SELECT COUNT(*) FROM assessment_store.blobs")[0][0],
                count,
            )
            self.assertEqual(
                query(directory, "SELECT COUNT(*) FROM assessment_store.objects")[0][0],
                1,
            )

    def test_non_canonical_legacy_bytes_are_kept_verbatim(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            content = b'{"b": 1,\n "a": [1, 2]}'
            sha = store.put_bytes(content)
            store.flush()
            self.assertEqual(Store(directory).get_bytes(sha), content)

    def test_corruption_and_reserved_keys_are_rejected(self):
        import backend.storage as storage

        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            with self.assertRaises(ValueError):
                store.put_value({"$rows": []})
            sha = store.put_value(rows(200))
            store.flush()
            blob = sorted(blobs(directory))[0]
            with storage.for_root(directory).write("research") as con:
                con.execute(
                    "UPDATE assessment_store.blobs SET content = ? WHERE sha256 = ?",
                    [gzip.compress(b"[]", mtime=0), blob],
                )
            with self.assertRaisesRegex(ValueError, "checksum"):
                Store(directory).get_bytes(sha)

    def test_unmigrated_objects_fall_back_to_verified_legacy_files(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            content = canonical({"a": 1})
            legacy = (
                Path(directory)
                / "data/derived/oil_market/objects"
                / f"{sha256(content)}.json"
            )
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(content)
            self.assertEqual(store.get_bytes(sha256(content)), content)
            legacy.write_bytes(b'{"a":2}')
            with self.assertRaisesRegex(ValueError, "checksum"):
                store.get_bytes(sha256(content))

    def test_legacy_filesystem_store_stays_readable(self):
        """Objects saved in data/derived/oil_market/cas before the database store resolve, verified."""
        with tempfile.TemporaryDirectory() as directory:
            value = dict(rows=rows(300), note="legacy")
            sha = sha256(canonical(value))
            node = {"rows": {"$rows": [], "$vol": None}, "note": "legacy"}
            content = canonical(value["rows"])
            blob = sha256(content)
            cas = Path(directory) / "data/derived/oil_market/cas"
            (cas / blob[:2]).mkdir(parents=True)
            (cas / blob[:2] / f"{blob}.gz").write_bytes(gzip.compress(content, mtime=0))
            node["rows"]["$rows"] = [blob]
            (cas / "refs" / sha[:2]).mkdir(parents=True)
            (cas / "refs" / sha[:2] / f"{sha}.json.gz").write_bytes(
                gzip.compress(
                    canonical(
                        dict(
                            format="oil-market-cas-v1",
                            sha256=sha,
                            size=len(canonical(value)),
                            node=node,
                        )
                    ),
                    mtime=0,
                )
            )
            store = Store(directory)
            self.assertTrue(store.has(sha))
            self.assertEqual(store.get_bytes(sha), canonical(value))

    def test_flush_is_bounded_and_retry_is_idempotent(self):
        import backend.analytics.assessment.storage as module

        with (
            tempfile.TemporaryDirectory() as directory,
            unittest.mock.patch.object(module, "FLUSH_BYTES", 20_000),
        ):
            store = Store(directory)
            sha = store.put_value(
                rows(3000)
            )  # buffer exceeds 20 kB: committed in several transactions
            store.flush()
            self.assertGreater(store.written["transactions"], 3)
            self.assertEqual(store.pending(), dict(blobs=0, objects=0, bytes=0))
            committed = query(directory, "SELECT COUNT(*) FROM assessment_store.blobs")[
                0
            ][0]
            # An interrupted run committed blobs but not the object; the retry adds only what is missing.
            again = Store(directory)
            self.assertEqual(again.put_value(rows(3000)), sha)
            again.flush()
            self.assertEqual(
                query(directory, "SELECT COUNT(*) FROM assessment_store.blobs")[0][0],
                committed,
            )
            self.assertEqual(
                Store(directory).get_value(sha), json.loads(canonical(rows(3000)))
            )


class LedgerTests(unittest.TestCase):
    @staticmethod
    def result(direction, current, recent_pct=None):
        evidence = [
            dict(
                id="s1",
                title="Stocks",
                source="EIA",
                role="vote",
                eligible=True,
                direction=direction,
                period="2026-10-02",
                current=current,
                recent_pct=recent_pct,
                revision_id=7,
                input_sha256="a" * 64,
            )
        ]
        return dict(
            as_of="2026-10-12",
            methodology_version="oil-evidence-v4",
            overall={"direction": direction, "confidence": "low", "state": "s"},
            market_confirmation={"direction": "neutral"},
            dimensions={"inventories": {"direction": direction, "evidence": evidence}},
            supplemental=[],
            forecast_analysis={
                "steo": {
                    "balances": [
                        {
                            "period": "2026-11",
                            "implied_balance": -0.5,
                            "direction": "bullish",
                        }
                    ]
                }
            },
            input_hashes={"steo": "b" * 64},
        )

    @staticmethod
    def query(root, sql):
        import backend.storage as storage
        from backend.analytics.assessment.ledger import DATABASE

        with storage.for_root(root).read(DATABASE) as con:
            return con.execute(sql).fetchall()

    def test_historical_research_uses_verified_publications(self):
        import backend.storage as storage
        from backend.analytics.assessment.api import history
        from backend.analytics.assessment.history import publish

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entries = []
            for price, catalog_time in enumerate(
                (
                    "2026-10-12T10:00:00Z",
                    "2026-10-12T10:00:00Z",
                    "2026-10-13T10:00:00Z",
                    "2026-10-12T10:00:00Z",
                )
            ):
                result = self.result("bullish", float(price))
                result["audit"] = {"catalog_published_at": catalog_time}
                entries.append(publish(root, result)["assessment_id"])

            with storage.for_root(root).write("research") as con:
                for aid, time in zip(entries, ("11:00:00Z", "12:00:00Z", None, None)):
                    if time:
                        con.execute(
                            "UPDATE assessment_store.assessments SET published_at = ? WHERE assessment_id = ?",
                            [f"2026-10-12T{time}", aid],
                        )

            self.assertEqual(
                [(e["assessment_id"], e["availability"]) for e in history(root)],
                list(
                    zip(
                        entries,
                        ("point_in_time", "point_in_time", "look_ahead", "unverified"),
                    )
                ),
            )
            self.assertEqual(
                self.query(
                    root, "SELECT assessment_id FROM assessment_ledger.daily_close"
                ),
                [(entries[1],)],
            )
            self.assertEqual(
                self.query(
                    root,
                    "SELECT DISTINCT seq FROM assessment_ledger.forecast_vintages ORDER BY seq",
                ),
                [(0,), (1,)],
            )
            self.assertEqual(
                self.query(root, "SELECT count(*) FROM assessment_store.assessments"),
                [(4,)],
            )

    def test_pre_v5_opec_forecasts_are_excluded_from_historical_research(self):
        import backend.storage as storage
        from backend.analytics.assessment.api import history
        from backend.analytics.assessment.history import publish

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entries = []
            for price, version in enumerate(("oil-evidence-v4", "oil-evidence-v5")):
                result = self.result("bullish", float(price))
                result["methodology_version"] = version
                result["audit"] = {"catalog_published_at": "2026-10-12T10:00:00Z"}
                result["forecast_analysis"]["opec"] = {
                    "revisions": [{"region": "World", "period": "2027", "current": 109}]
                }
                entries.append(publish(root, result)["assessment_id"])
            with storage.for_root(root).write("research") as con:
                con.execute("""
                    UPDATE assessment_store.assessments
                    SET published_at = '2026-10-12T11:00:00Z'
                """)
            self.assertEqual(
                [(e["assessment_id"], e["availability"]) for e in history(root)],
                list(zip(entries, ("unverified", "point_in_time"))),
            )
            self.assertEqual(
                self.query(
                    root, "SELECT DISTINCT seq FROM assessment_ledger.forecast_vintages"
                ),
                [(1,)],
            )

    def test_publish_indexes_signals_in_history_order_and_rebuilds(self):
        from backend.analytics.assessment.history import publish
        from backend.analytics.assessment.ledger import catch_up, path

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            publish(root, self.result("bullish", 100.0))
            publish(root, self.result("bearish", 101.0))
            self.assertTrue(path(root).name.endswith(".duckdb"))
            q = lambda sql: self.query(root, sql)
            self.assertEqual(
                [
                    r[0]
                    for r in q(
                        "SELECT overall_direction FROM assessment_ledger.assessments ORDER BY seq"
                    )
                ],
                ["bullish", "bearish"],
            )
            self.assertEqual(
                q("SELECT COUNT(*) FROM assessment_ledger.evidence_revisions")[0][0], 2
            )
            self.assertEqual(
                q(
                    "SELECT value, vintage_sha256 FROM assessment_ledger.forecasts WHERE metric='implied_balance'"
                ),
                [(-0.5, "b" * 64)] * 2,
            )
            self.assertEqual(q("SELECT * FROM assessment_ledger.daily_close"), [])
            before = q(
                "SELECT * FROM assessment_ledger.evidence_signals ORDER BY assessment_id"
            )
            self.assertEqual(catch_up(root), 0)
            catch_up(root, rebuild=True)
            self.assertEqual(
                q(
                    "SELECT * FROM assessment_ledger.evidence_signals ORDER BY assessment_id"
                ),
                before,
            )

    def test_rebuild_keeps_previous_ledger_visible_until_commit(self):
        import backend.storage as storage
        from backend.analytics.assessment import ledger_store
        from backend.analytics.assessment.history import publish
        from backend.analytics.assessment.ledger import catch_up

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for price in range(5):
                publish(root, self.result("bullish", price))
            with storage.for_root(root).write("research") as con:
                con.execute(
                    "UPDATE assessment_ledger.assessments SET indexed_at = '2026-10-12'"
                )

            def index_state():
                return [
                    self.query(
                        root, f"SELECT * FROM assessment_ledger.{table} ORDER BY ALL"
                    )
                    for table in ledger_store.TABLES
                ]

            previous = index_state()
            insert = ledger_store._insert
            observed = []

            def interrupt(con, table, data):
                insert(con, table, data)
                if (
                    table == "assessments"
                    and con.execute(
                        "SELECT count(*) FROM assessment_ledger.assessments"
                    ).fetchall()[0][0]
                    >= 3
                ):
                    observed.extend(reader.submit(index_state).result(timeout=10))
                    raise KeyboardInterrupt

            db = storage.for_root(root).database("research")
            marker = db.commit_marker().read_bytes()
            with ThreadPoolExecutor(max_workers=1) as reader:
                with unittest.mock.patch.object(ledger_store, "_insert", interrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        catch_up(root, rebuild=True)

            self.assertEqual(index_state(), previous)
            self.assertEqual(observed, previous)
            self.assertEqual(db.commit_marker().read_bytes(), marker)
            self.assertEqual(catch_up(root, rebuild=True), 5)
            self.assertEqual(catch_up(root), 0)
            rebuilt = index_state()
            self.assertEqual(rebuilt[:-1], previous[:-1])
            self.assertEqual(
                [row[:-1] for row in rebuilt[-1]], [row[:-1] for row in previous[-1]]
            )
            self.assertNotEqual(rebuilt[-1], previous[-1])

    def test_rebuild_rejects_bad_snapshot_before_writing(self):
        import backend.storage as storage
        from backend.analytics.assessment import api
        from backend.analytics.assessment.history import (
            history,
            publish,
            snapshot_bytes,
        )
        from backend.analytics.assessment.ledger import catch_up, clear, indexed_ids

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for price in range(5):
                result = self.result("bullish", price)
                result["audit"] = {"catalog_published_at": "2026-10-12T10:00:00Z"}
                publish(root, result)
            db = storage.for_root(root).database("research")
            with db.write() as con:
                con.execute(
                    "UPDATE assessment_store.assessments SET published_at = '2026-10-12T11:00:00Z'"
                )
            entries = history(root)
            saved_bytes = [snapshot_bytes(root, entry) for entry in entries]
            digest = entries[-1]["sha256"]
            sql = "SELECT node FROM assessment_store.objects WHERE sha256 = ?"
            original = query(root, sql, [digest])[0][0]
            ref = json.loads(gzip.decompress(original))
            ref["node"] = {
                "assessment_id": entries[-1]["assessment_id"],
                "as_of": "2026-10-11",
            }
            update = "UPDATE assessment_store.objects SET node = ? WHERE sha256 = ?"
            with db.write() as con:
                con.execute(update, [gzip.compress(canonical(ref)), digest])

            marker = db.commit_marker().read_bytes()
            ids = indexed_ids(root)
            evidence = self.query(
                root, "SELECT * FROM assessment_ledger.forecast_vintages ORDER BY ALL"
            )
            self.assertTrue(evidence)
            with unittest.mock.patch.object(db, "write", wraps=db.write) as write:
                with self.assertRaisesRegex(ValueError, "checksum"):
                    catch_up(root, rebuild=True)
                write.assert_not_called()
            self.assertEqual(indexed_ids(root), ids)
            self.assertEqual(db.commit_marker().read_bytes(), marker)
            self.assertEqual(
                self.query(
                    root,
                    "SELECT * FROM assessment_ledger.forecast_vintages ORDER BY ALL",
                ),
                evidence,
            )

            # With no usable index, the existing availability state remains explicit.
            clear(root)
            with self.assertRaisesRegex(ValueError, "checksum"):
                catch_up(root, rebuild=True)
            self.assertEqual(indexed_ids(root), [])
            self.assertEqual(
                self.query(root, "SELECT * FROM assessment_ledger.forecast_vintages"),
                [],
            )
            self.assertEqual(
                [entry["availability"] for entry in api.history(root)],
                ["unverified"] * 5,
            )

            with db.write() as con:
                con.execute(update, [original, digest])
            self.assertEqual(catch_up(root, rebuild=True), 5)
            self.assertEqual(indexed_ids(root), ids)
            self.assertEqual(
                [snapshot_bytes(root, entry) for entry in entries], saved_bytes
            )
            self.assertEqual(
                self.query(
                    root,
                    "SELECT * FROM assessment_ledger.forecast_vintages ORDER BY ALL",
                ),
                evidence,
            )

    def test_rebuild_retries_if_an_assessment_is_published_during_validation(self):
        from backend.analytics.assessment import history
        from backend.analytics.assessment.ledger import catch_up, indexed_ids

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = history.publish(root, self.result("bullish", 100.0))
            snapshot_bytes = history.snapshot_bytes
            published = []

            def snapshot_then_publish(root, entry):
                content = snapshot_bytes(root, entry)
                with unittest.mock.patch.object(
                    history, "snapshot_bytes", snapshot_bytes
                ):
                    published.append(
                        history.publish(root, self.result("bearish", 101.0))
                    )
                return content

            with unittest.mock.patch.object(
                history, "snapshot_bytes", snapshot_then_publish
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "history changed during rebuild"
                ):
                    catch_up(root, rebuild=True)

            expected = [first["assessment_id"], published[0]["assessment_id"]]
            self.assertEqual(indexed_ids(root), expected)
            self.assertEqual(catch_up(root, rebuild=True), 2)
            self.assertEqual(indexed_ids(root), expected)

    def test_publication_is_atomic_with_its_ledger_rows(self):
        from backend.analytics.assessment.history import (
            history as saved_history,
            publish,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            publish(root, self.result("bullish", 100.0))
            with unittest.mock.patch(
                "backend.analytics.assessment.ledger_store._record",
                side_effect=RuntimeError("crash before commit"),
            ):
                with self.assertRaises(RuntimeError):
                    publish(root, self.result("bearish", 99.0))
            self.assertEqual(
                len(saved_history(root)), 1, "no assessment row without its ledger rows"
            )
            self.assertEqual(
                self.query(root, "SELECT COUNT(*) FROM assessment_ledger.assessments")[
                    0
                ][0],
                1,
            )
            saved = publish(
                root, self.result("bearish", 99.0)
            )  # the retry publishes it once
            self.assertEqual(
                [e["assessment_id"] for e in saved_history(root)][-1],
                saved["assessment_id"],
            )
            self.assertEqual(
                publish(root, self.result("bearish", 99.0))["assessment_id"],
                saved["assessment_id"],
            )
            self.assertEqual(len(saved_history(root)), 2)
            self.assertEqual(
                self.query(root, "SELECT COUNT(*) FROM assessment_ledger.assessments")[
                    0
                ][0],
                2,
            )

    def test_append_is_idempotent_and_a_rerun_adds_nothing(self):
        from backend.analytics.assessment.history import publish, snapshot_bytes
        from backend.analytics.assessment.ledger import catch_up, clear, record

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            publish(root, self.result("bullish", 100.0))
            publish(root, self.result("bearish", 0.0, recent_pct=0.0))
            from backend.analytics.assessment.history import history as saved_history

            history = saved_history(root)
            self.assertFalse((root / "data/derived/oil_market/history.json").exists())
            counts = lambda: [
                self.query(root, f"SELECT COUNT(*) FROM assessment_ledger.{t}")[0][0]
                for t in (
                    "assessments",
                    "dimension_signals",
                    "evidence_signals",
                    "forecasts",
                    "changes",
                )
            ]
            first = counts()
            saved = json.loads(snapshot_bytes(root, history[1]))
            self.assertFalse(
                record(root, saved, history[1]["sha256"], 1)
            )  # already indexed: nothing written
            self.assertEqual(catch_up(root), 0)
            self.assertEqual(counts(), first)
            # Interrupted catch-up: only the first assessment indexed; a re-run completes it, in history order.
            clear(root)
            record(
                root,
                json.loads(snapshot_bytes(root, history[0])),
                history[0]["sha256"],
                0,
            )
            self.assertEqual(catch_up(root), 1)
            self.assertEqual(catch_up(root), 0)
            self.assertEqual(counts(), first)
            # 0 stays 0 and a missing value stays NULL.
            rows = self.query(
                root,
                "SELECT current, recent_change, recent_pct FROM assessment_ledger.evidence_signals "
                "ORDER BY current",
            )
            self.assertEqual(rows, [(0.0, None, 0.0), (100.0, None, None)])


if __name__ == "__main__":
    unittest.main()
