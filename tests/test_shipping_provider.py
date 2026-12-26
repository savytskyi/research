import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from backend.markets.energy.shipping import PortWatchProvider, ShippingAccessUnavailable
from backend.collectors.monitoring.portwatch import Client, sync


class ShippingProviderTests(unittest.TestCase):
    def test_status_and_history_do_not_claim_empty_coverage(self):
        with TemporaryDirectory() as directory:
            provider = PortWatchProvider(directory)  # No recorded usage decision.
            self.assertEqual(provider.status().state, "permission_required")
            with self.assertRaisesRegex(ShippingAccessUnavailable, "permission"):
                provider.history(("chokepoint6",), date(2019, 1, 1), date(2026, 10, 8))

    def test_only_dated_written_permission_with_reference_enables_collection(self):
        cases = [
            (
                {"basis": "commercial", "decided_on": "2026-10-10"},
                "permission_required",
            ),
            (
                {"basis": "personal_noncommercial", "decided_on": "2026-10-10"},
                "permission_required",
            ),
            (
                {
                    "basis": "personal_noncommercial",
                    "written_permission": False,
                    "decided_on": "soon",
                },
                "permission_required",
            ),
            (
                {
                    "basis": "personal_noncommercial",
                    "written_permission": False,
                    "decided_on": "2026-10-10",
                },
                "permission_required",
            ),
            (
                {
                    "basis": "personal_noncommercial",
                    "written_permission": True,
                    "decided_on": "2026-10-10",
                },
                "permission_required",
            ),
            (
                {
                    "basis": "written_permission",
                    "written_permission": True,
                    "decided_on": "2026-10-10",
                },
                "permission_required",
            ),
            (
                {
                    "basis": "written_permission",
                    "written_permission": True,
                    "permission_reference": "   ",
                    "decided_on": "2026-10-10",
                },
                "permission_required",
            ),
            (
                {
                    "basis": "written_permission",
                    "written_permission": True,
                    "permission_reference": 1,
                    "decided_on": "2026-10-10",
                },
                "permission_required",
            ),
            (
                {
                    "basis": "written_permission",
                    "written_permission": True,
                    "permission_reference": "IMF ref",
                    "decided_on": "2026-10-10",
                },
                "available",
            ),
        ]
        for usage, state in cases:
            with self.subTest(usage=usage), TemporaryDirectory() as directory:
                config = Path(directory) / "config"
                config.mkdir()
                (config / "portwatch_usage.json").write_text(json.dumps(usage))
                self.assertEqual(PortWatchProvider(directory).status().state, state)

    def test_personal_declaration_cannot_authorize_requests_even_with_switch_on(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / ".env").write_text("DATA_SOURCE_PORTWATCH_ENABLED=true\n")
            (root / "config/portwatch_usage.json").write_text(
                json.dumps(
                    {
                        "basis": "personal_noncommercial",
                        "written_permission": False,
                        "decided_on": "2026-10-10",
                    }
                )
            )
            fetch = Mock()
            with self.assertRaises(ShippingAccessUnavailable):
                Client(root, fetch=fetch).layer("test")
            fetch.assert_not_called()
            self.assertFalse((root / "data").exists())

    def test_operator_record_passes_sync_preflight(self):
        from backend.collectors.monitoring.provider_state import portwatch_access

        with TemporaryDirectory() as directory:
            test_root = Path(directory)
            (test_root / "config").mkdir()
            (test_root / "config/portwatch_usage.json").write_text(
                json.dumps(
                    {
                        "basis": "written_permission",
                        "written_permission": True,
                        "permission_reference": "Synthetic test reference",
                        "decided_on": "2026-01-01",
                    }
                )
            )
            self.assertIsNone(
                portwatch_access(test_root, "portwatch")
            )  # None means "collect".
            self.assertFalse(
                (test_root / "state").exists()
            )  # A permitted run records no skip.

    def test_transport_is_blocked_before_network_or_cache_write(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            fetch = Mock(side_effect=AssertionError("Network must not be called"))
            client = Client(root, fetch=fetch)
            with self.assertRaises(ShippingAccessUnavailable):
                client.request("https://portwatch.imf.org/")
            fetch.assert_not_called()
            self.assertEqual(list(root.iterdir()), [])
            self.assertEqual(client.receipts, [])

    def test_sync_reports_permission_required_without_publishing(self):
        config = json.loads(
            (Path(__file__).resolve().parents[1] / "config/portwatch.json").read_text()
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            fetch = Mock(side_effect=AssertionError("Network must not be called"))
            result = sync(root, config, client=Client(root, fetch=fetch))
            self.assertEqual(result.state, "permission_required")
            fetch.assert_not_called()
            self.assertFalse((root / "data/clean/portwatch/current.json").exists())
            health = json.loads((root / "state/portwatch_health.json").read_text())
            self.assertEqual(health["poll_status"], "permission_required")
            self.assertIn("permission", health["detail"])


if __name__ == "__main__":
    unittest.main()
