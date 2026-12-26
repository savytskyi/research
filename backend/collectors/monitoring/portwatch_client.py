"""Verified IMF PortWatch ArcGIS transport shared by the two collectors."""

from urllib.parse import urlparse

from backend.collectors.monitoring.official_store import digest
from backend.collectors.monitoring.portwatch_policy import require_portwatch_access
from backend.storage.path_io import atomic_write_bytes
from backend.common.common import utc_now
from backend.common.data_providers import require
from backend.common.http import get


CATALOG = "https://portwatch.imf.org/api/search/v1/collections/dataset/items/"


CATEGORIES = (
    "container",
    "dry_bulk",
    "general_cargo",
    "roro",
    "tanker",
    "cargo",
    "total",
)


class Client:
    def __init__(self, root, fetch=get):
        self.root, self.fetch, self.receipts = root, fetch, []

    def request(self, url, **params):
        # Gate the live transport itself, including direct Client callers.
        # Offline fixtures may still exercise normalization and publication.
        require_portwatch_access(self.root)
        require("portwatch", self.root)
        response = self.fetch(url, params={"f": "json", **params}, timeout=60)
        captured = utc_now()
        sha = digest(response.content)
        path = f"data/raw/portwatch/payloads/{sha}.json"
        if not (self.root / path).exists():
            atomic_write_bytes(self.root / path, response.content)
        receipt = dict(
            source_url=response.url,
            retrieved_at=captured,
            raw_path=path,
            raw_sha256=sha,
            http_status=response.status_code,
            last_modified=response.headers.get("Last-Modified", ""),
        )
        self.receipts.append(receipt)
        body = response.json()
        if "error" in body:
            raise ValueError(f"ArcGIS query failed: {body['error']}")
        return body, receipt

    def layer(self, item_id):
        item, _ = self.request(CATALOG + item_id)
        props = item["properties"]
        url = props["url"]
        parsed = urlparse(url)
        if (
            props["access"] != "public"
            or props["owner"] != "IMF-portwatch_imf_dataviz"
            or parsed.scheme != "https"
            or parsed.netloc != "services9.arcgis.com"
            or not parsed.path.startswith("/weJ1QsnbMYJlCHdG/arcgis/rest/services/")
            or not parsed.path.endswith("/FeatureServer")
        ):
            raise ValueError("Unexpected PortWatch publisher/service")
        service, _ = self.request(url)
        layers = service.get("layers", []) + service.get("tables", [])
        if len(layers) != 1:
            raise ValueError("Ambiguous PortWatch layer")
        url += "/" + str(layers[0]["id"])
        metadata, _ = self.request(url)
        if metadata["serviceItemId"] != item_id:
            raise ValueError("Service item mismatch")
        return url, metadata

    def pages(self, url, metadata, where):
        """Stable ordering, explicit count reconciliation, bounded pages; no silent truncation."""
        count, _ = self.request(url + "/query", where=where, returnCountOnly="true")
        expected = count["count"]
        rows = []
        size = min(metadata["maxRecordCount"], 1000)
        while len(rows) < expected:
            body, receipt = self.request(
                url + "/query",
                where=where,
                outFields="*",
                returnGeometry="false",
                orderByFields=metadata["objectIdField"] + " ASC",
                resultOffset=len(rows),
                resultRecordCount=size,
            )
            page = body["features"]
            if not page:
                raise ValueError("Truncated query")
            rows.extend((f["attributes"], receipt) for f in page)
        if (
            len(rows) != expected
            or len({r[0][metadata["objectIdField"]] for r in rows}) != expected
        ):
            raise ValueError("Query count/duplicate mismatch")
        return rows
