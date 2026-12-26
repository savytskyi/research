"""Bounded public REST requests with the pacing used by the Platform connectors."""

from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
from time import monotonic, sleep

from backend.common.http import UA
from backend.common.paths import ROOT

from backend.common.data_providers import collection_url


MAX_RESPONSE = 16 * 1024 * 1024


class Throttled(ValueError):
    """Stop requests to this exchange until its next scheduler attempt."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        try:
            self.delay = max(60, int(retry_after))
        except (TypeError, ValueError):
            try:
                due = parsedate_to_datetime(retry_after)
                self.delay = max(
                    60, int((due - datetime.now(timezone.utc)).total_seconds())
                )
            except (TypeError, ValueError, OverflowError):
                self.delay = 900


class PublicApi:
    def __init__(self, session, spacing, *, root=ROOT):
        self.session = session
        self.root = root
        self.spacing = spacing
        self.next_request = {}

    def query(
        self, url, *, params=None, body=None, lane="public", max_response=MAX_RESPONSE
    ):
        sleep(max(0, self.next_request.get(lane, 0) - monotonic()))
        self.next_request[lane] = monotonic() + self.spacing[lane]
        with self.session.request(
            "GET" if body is None else "POST",
            collection_url(url, root=self.root),
            params=params,
            json=body,
            timeout=(8, 20),
            headers={"User-Agent": UA},
            stream=True,
        ) as response:
            # Leave HTTP and provider throttles visible to the existing scheduler's retry path.
            if response.status_code in (418, 429):
                raise Throttled(
                    f"Provider throttled {url} (HTTP {response.status_code})",
                    response.headers.get("Retry-After"),
                )
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                content.extend(chunk)
                if len(content) > max_response:
                    raise ValueError(f"Provider response exceeded {max_response} bytes")
            return json.loads(content, parse_float=Decimal)
