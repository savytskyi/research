import unittest
import urllib.error

import requests

from backend.common.http import flaky_host, retry_flaky, transient


class FlakyHostRetryTests(unittest.TestCase):
    def run_calls(self, url, outcomes):
        calls, waits = [], []

        def call():
            calls.append(1)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        try:
            return retry_flaky(call, url, sleep=waits.append), len(calls), waits
        except Exception as exc:
            return exc, len(calls), waits

    def test_statcan_timeouts_and_5xx_are_retried_then_succeed(self):
        url = "https://www150.statcan.gc.ca/t1/wds/rest/getFullTableDownloadCSV/25100075/en"
        result, calls, waits = self.run_calls(
            url,
            [
                TimeoutError("read timed out"),
                ConnectionError("Remote end closed"),
                "ok",
            ],
        )
        self.assertEqual((result, calls, waits), ("ok", 3, [30, 90]))

    def test_retries_are_bounded_and_4xx_is_not_retried(self):
        url = "https://www150.statcan.gc.ca/n1/tbl/csv/25100063-eng.zip"
        result, calls, _ = self.run_calls(url, [TimeoutError()] * 3)
        self.assertIsInstance(result, TimeoutError)
        self.assertEqual(calls, 3)
        gone = urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        result, calls, _ = self.run_calls(url, [gone])
        self.assertIs(result, gone)
        self.assertEqual(calls, 1)

    def test_other_hosts_are_called_once(self):
        result, calls, waits = self.run_calls(
            "https://example.com/data", [TimeoutError()]
        )
        self.assertIsInstance(result, TimeoutError)
        self.assertEqual((calls, waits), (1, []))
        self.assertFalse(flaky_host("https://notstatcan.gc.ca.evil.example/x"))

    def test_transient_classification(self):
        response = requests.Response()
        response.status_code = 503
        self.assertTrue(transient(requests.HTTPError(response=response)))
        response.status_code = 403
        self.assertFalse(transient(requests.HTTPError(response=response)))
        self.assertFalse(
            transient(ValueError("Unexpected Statistics Canada export target"))
        )


if __name__ == "__main__":
    unittest.main()
