"""Catalog.series(release_from_metadata=True): non-EIA weekly series (Mysteel) take each observation's release time from
its native `published_at`, so they carry a release time and survive point-in-time (as_of) views. Off by default, so every
other caller keeps the old behaviour (no release time, dropped from as_of views)."""

from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile
import unittest

from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.energy.units import convert
from backend.analytics.inventory_intel.data import Catalog


class NoEvents:
    def released_at(self, period):
        return None


class ReleaseMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        store = Store(cls.root)
        path = cls.root / "data/clean/mysteel.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1")
        series = Series(
            source="Mysteel",
            source_series_id="china_diesel_commercial_inventory_weekly",
            country="CN",
            commodity="oil",
            product="diesel_gasoil",
            metric="stocks",
            frequency="weekly",
            unit="kt",
            title="China diesel",
            scope="mysteel_commercial_gasoline_diesel",
        )

        def loader(content):
            yield (
                series,
                [
                    Observation(
                        period=p,
                        value=convert(v, "kt", "kt").value,
                        original_value=v,
                        original_unit="kt",
                        conversion={},
                        metadata=dict(native=dict(published_at=pub)) if pub else {},
                    )
                    for p, v, pub in [
                        ("2026-11-05", 10750.3, "2026-11-05T14:44:37+08:00"),
                        ("2026-11-12", 11137.0, "2026-11-12T14:24:11+08:00"),
                        ("2026-11-19", 11200.0, None),
                    ]
                ],
            )

        assert store.ingest(
            "Mysteel", "china_diesel_commercial_inventory_weekly", loader, path
        )
        store.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root)

    def series(self, **kw):
        c = Catalog(self.root)
        try:
            return c.series(
                "Mysteel", "china_diesel_commercial_inventory_weekly", NoEvents(), **kw
            )
        finally:
            c.close()

    def test_default_leaves_release_unknown(self):
        data = self.series()
        self.assertEqual([p.released_at for p in data.points], [None, None, None])
        as_of = datetime(2026, 11, 13, tzinfo=timezone.utc)
        self.assertEqual(self.series(as_of=as_of).points, [])

    def test_metadata_release_times_and_as_of(self):
        data = self.series(release_from_metadata=True)
        self.assertEqual(
            [p.released_at for p in data.points],
            ["2026-11-05T14:44:37+08:00", "2026-11-12T14:24:11+08:00", None],
        )
        # 2026-11-12 06:24 UTC is the second release; an as_of just before it sees only the first week.
        before = self.series(
            release_from_metadata=True,
            as_of=datetime(2026, 11, 12, 6, 0, tzinfo=timezone.utc),
        )
        self.assertEqual([p.period for p in before.points], ["2026-11-05"])
        after = self.series(
            release_from_metadata=True,
            as_of=datetime(2026, 11, 12, 7, 0, tzinfo=timezone.utc),
        )
        self.assertEqual([p.period for p in after.points], ["2026-11-05", "2026-11-12"])


if __name__ == "__main__":
    unittest.main()
