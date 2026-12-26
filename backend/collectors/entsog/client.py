"""Small, serialized requests following ENTSOG TP API manual v3 (2025-10-01)."""

import time
import logging
import requests
from backend.common.http import retry_after_seconds

from backend.common.data_providers import require

BASE = "https://transparency.entsog.eu/api/v1/"
INDICATORS = ("Physical Flow", "Nomination", "Firm Technical")


class EntsogError(RuntimeError):
    pass


class UpstreamUnavailable(EntsogError):
    """All attempts returned provider-side server errors."""


class BudgetExhausted(EntsogError):
    pass


class ArchivedData(EntsogError):
    """The official API explicitly redirects this date range to TP Archives."""


class SplitRequest(EntsogError):
    """A bounded operational query still timed out; reduce its point dimension."""


def retry_delay(value, attempt):
    return min(60, max(2 ** (attempt + 1), retry_after_seconds(value)))


class Client:
    def __init__(
        self, budget=180, session=None, sleep=time.sleep, clock=time.monotonic
    ):
        self.remaining = budget
        self._owns_session = session is None
        self.session = session or requests.Session()
        self.sleep = sleep
        self.clock = clock
        self.next_request = (
            self.clock() + 10.1
        )  # Also space sequential collector invocations.

    def close(self):
        if self._owns_session:
            self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def pace(self):
        # Official FAQ: at most six serialized API calls per minute. Share
        # pacing across reference, operational, retry and archive requests.
        delay = max(0, self.next_request - self.clock())
        if delay:
            self.sleep(delay)
        self.next_request = self.clock() + 10.1

    def get(self, endpoint, params):
        statuses = []
        for attempt in range(4):
            if self.remaining <= 0:
                raise BudgetExhausted(
                    "Request budget reached; backfill resumes next sync"
                )
            self.remaining -= 1
            self.pace()
            try:
                require("entsog")
                response = self.session.get(
                    BASE + endpoint, params=params, timeout=(15, 70)
                )
                if (
                    response.status_code in (502, 504)
                    and endpoint == "operationaldatas"
                    and len(params.get("pointDirection", "").split(",")) > 6
                ):
                    raise SplitRequest(
                        "Operational gateway timeout; retry smaller point groups"
                    )
                if response.status_code == 404 and endpoint == "operationaldatas":
                    try:
                        message = response.json().get("message", "")
                    except (ValueError, AttributeError):
                        message = ""
                    if (
                        "archived on a rolling basis" in message
                        and "TP Archives" in message
                    ):
                        raise ArchivedData(message)
                if response.status_code == 429 or response.status_code >= 500:
                    statuses.append(response.status_code)
                    delay = retry_delay(response.headers.get("Retry-After", 0), attempt)
                    logging.warning(
                        "ENTSOG HTTP %s; retry %s/4 after %ss",
                        response.status_code,
                        attempt + 1,
                        delay,
                    )
                    self.sleep(delay)
                    continue
                response.raise_for_status()
                data = response.json()
                # Do not silently accept an error object, truncated response, or default limit.
                rows = next(
                    (v for k, v in data.items() if k.lower() == endpoint.lower()), None
                )
                meta = data.get("meta", {})
                # With periodize=0, ENTSOG total can count expanded periods rather than rows.
                interval_response = (
                    endpoint == "operationaldatas"
                    and params.get("periodize") == 0
                    and params.get("limit") == -1
                    and meta.get("limit") == -1
                )
                if (
                    not isinstance(rows, list)
                    or meta.get("count") != len(rows)
                    or (not interval_response and meta.get("total") != len(rows))
                ):
                    raise EntsogError("Incomplete or malformed ENTSOG response")
                return data, rows
            except (requests.Timeout, requests.ConnectionError) as exc:
                if (
                    isinstance(exc, requests.Timeout)
                    and endpoint == "operationaldatas"
                    and len(params.get("pointDirection", "").split(",")) > 6
                ):
                    raise SplitRequest(
                        "Operational timeout; retry smaller point groups"
                    ) from None
                if attempt == 3:
                    raise EntsogError("ENTSOG network request failed") from None
                logging.warning("ENTSOG network timeout; retry %s/4", attempt + 1)
                self.sleep(2 ** (attempt + 1))
        if len(statuses) == 4 and all(status >= 500 for status in statuses):
            raise UpstreamUnavailable(
                f"ENTSOG {endpoint} returned HTTP {statuses[-1]} after bounded retries"
            )
        raise EntsogError(f"ENTSOG {endpoint} unavailable after bounded retries")

    def records(self, points, start, end):
        params = {
            "pointDirection": ",".join(p["source_point_direction"] for p in points),
            "indicator": ",".join(INDICATORS),
            "periodType": "day",
            "periodize": 0,
            "from": start,
            "to": end,
            "timeZone": "WET",
            "limit": -1,
            "includeExemptions": 1,
        }
        try:
            return self.get("operationaldatas", params)
        except SplitRequest:
            middle = len(points) // 2
            payloads, rows = [], []
            for subset in (points[:middle], points[middle:]):
                payload, selected = self.records(subset, start, end)
                payloads.append(
                    dict(
                        points=[p["source_point_direction"] for p in subset],
                        response=payload,
                    )
                )
                rows.extend(selected)
            return dict(
                split_requests=payloads,
                reason="Operational timeout; smaller serialized requests",
            ), rows

    def archive_request(self, endpoint, params):
        # Small independent allowance: live backfill cannot starve annual archives.
        for attempt in range(4):
            self.pace()
            try:
                require("entsog")
                response = self.session.get(
                    BASE + endpoint, params=params, timeout=(15, 120)
                )
                if response.status_code == 429 or response.status_code >= 500:
                    self.sleep(
                        retry_delay(response.headers.get("Retry-After"), attempt)
                    )
                    continue
                response.raise_for_status()
                return response
            except (requests.Timeout, requests.ConnectionError):
                if attempt == 3:
                    raise EntsogError(
                        "Archive download interrupted; no checkpoint committed"
                    ) from None
                self.sleep(2 ** (attempt + 1))
        raise EntsogError("Archive unavailable after bounded retries")

    def archive_catalog(self):
        response = self.archive_request("archives", {"archive_type": 16})
        payload = response.json()
        rows = payload.get("archives")
        if not isinstance(rows, list) or any(
            str(r.get("archive_type")) != "16" for r in rows
        ):
            raise EntsogError("Malformed official annual archive catalogue")
        return payload, rows

    def archive_download(self, entry, link):
        params = {"archive_type": 16, "id": entry["id"], "link": link}
        response = self.archive_request("download", params)
        raw = response.content
        length = response.headers.get("Content-Length")
        if (
            length
            and not response.headers.get("Content-Encoding")
            and len(raw) != int(length)
        ):
            raise EntsogError("Truncated archive download")
        if not raw or not response.headers.get(
            "Content-Disposition", ""
        ).lower().endswith('.csv"'):
            raise EntsogError("Expected official CSV archive")
        return raw, response.url
