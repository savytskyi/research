"""Authenticated, paced GIE v2 requests. Never log headers or response bodies."""

import math
import time
import requests

from backend.common.http import retry_after_seconds

from backend.common.data_providers import require


class GieError(RuntimeError):
    def __init__(self, reason="", *, category="malformed_response", http_status=None):
        super().__init__(reason)
        self.category, self.http_status = category, http_status


class Client:
    def __init__(self, key, session=None, sleep=time.sleep):
        if not key:
            raise GieError("Set GIE_API_KEY with access to both AGSI and ALSI")
        self._owns_session = session is None
        self.session = session or requests.Session()
        self.key, self.sleep = key, sleep
        self.last_request = None

    def close(self):
        if self._owns_session:
            self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def get(self, platform, path="", params=None):
        if platform not in ("agsi", "alsi") or path not in ("", "/about"):
            raise GieError("Unsupported GIE endpoint")
        for attempt in range(4):
            if self.last_request is not None:
                self.sleep(max(0, 1.1 - (time.monotonic() - self.last_request)))
            self.last_request = time.monotonic()
            try:
                require("gie")
                response = self.session.get(
                    f"https://{platform}.gie.eu/api{path}",
                    params=params,
                    headers={"x-key": self.key, "Accept": "application/json"},
                    timeout=(15, 90),
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                if attempt == 3:
                    raise GieError(
                        f"GIE network request failed ({type(exc).__name__})",
                        category="network",
                    ) from None
                self.sleep(2**attempt)
                continue
            if response.status_code in (429, 500, 502, 503, 504):
                if attempt == 3:
                    raise GieError(
                        f"GIE HTTP {response.status_code}; retry later",
                        category="rate_limit"
                        if response.status_code == 429
                        else "upstream",
                        http_status=response.status_code,
                    )
                # GIE documents a 60-second cooldown. Respect longer Retry-After.
                raw_retry = response.headers.get("Retry-After")
                try:
                    retry_after = float(raw_retry or 0)
                except (TypeError, ValueError):
                    retry_after = retry_after_seconds(raw_retry, default=60.0)
                if not math.isfinite(retry_after) or retry_after > 60:
                    raise GieError(
                        "GIE retry deferred; server cooldown exceeds bounded retry allowance",
                        category="rate_limit"
                        if response.status_code == 429
                        else "upstream",
                        http_status=response.status_code,
                    )
                delay = max(
                    60 if response.status_code == 429 else 2**attempt, retry_after
                )
                self.sleep(delay)
                continue
            if response.status_code != 200:
                raise GieError(
                    f"GIE HTTP {response.status_code}; check API access",
                    category="authentication"
                    if response.status_code in (401, 403)
                    else "http",
                    http_status=response.status_code,
                )
            try:
                payload = response.json()
            except ValueError:
                raise GieError("GIE returned invalid JSON") from None
            if isinstance(payload, dict) and (
                payload.get("error") or payload.get("message") and "data" not in payload
            ):
                # Observed transient: the same window succeeds on a later request.
                if attempt == 3:
                    raise GieError(
                        "GIE API returned an error response",
                        category="api_error",
                        http_status=200,
                    )
                self.sleep(2**attempt)
                continue
            return payload
        raise GieError("GIE request failed")

    def records(self, platform, params, start, end):
        page, last, result, days = 1, 1, [], set()
        while page <= last:
            payload = self.get(
                platform,
                params={**params, "from": start, "to": end, "size": 300, "page": page},
            )
            if not isinstance(payload, dict) or not isinstance(
                payload.get("data"), list
            ):
                raise GieError("Invalid GIE page")
            try:
                reported = int(payload["last_page"])
            except (KeyError, ValueError, TypeError):
                raise GieError("Invalid GIE pagination") from None
            if page == 1 and reported == 0 and not payload["data"]:
                return []
            if reported < 1 or reported > 10000 or (page > 1 and reported != last):
                raise GieError("Inconsistent GIE pagination")
            last = reported
            if not payload["data"] and last > 1:
                raise GieError("Missing GIE page")
            for row in payload["data"]:
                if not isinstance(row, dict):
                    raise GieError("Invalid GIE data row")
                expected = (
                    params.get("facility")
                    or params.get("country")
                    or params.get("type")
                )
                if (
                    row.get("code")
                    and expected
                    and str(row["code"]).upper() != str(expected).upper()
                ):
                    raise GieError("Unexpected GIE dataset identity")
                day = row.get("gasDayStart", "")
                if not isinstance(day, str):
                    raise GieError("Invalid GIE gas day")
                if not start <= day <= end or day in days:
                    raise GieError("Unexpected or repeated GIE gas day")
                days.add(day)
                result.append({k: v for k, v in row.items() if k != "children"})
            page += 1
        return sorted(result, key=lambda row: row["gasDayStart"])
