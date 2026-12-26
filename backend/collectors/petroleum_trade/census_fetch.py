"""Bounded, resumable Census prefix queries. Checkpoints never publish partial partitions."""

import hashlib
import json

import requests

from backend.storage.path_io import atomic_write_bytes
from backend.common.common import atomic_write_json, utc_now
from backend.common.quota import retry_after
from backend.collectors.petroleum_trade.normalize import (
    census,
    census_port,
    echoed_fields,
)

from backend.common.data_providers import collection_url


class PartitionPending(Exception):
    """Partition made progress or reached its work slice; continue with other tasks."""


class RunBudgetReached(Exception):
    """No further HTTP attempts may be made in this run."""


class InvalidCensusResponse(ValueError):
    """A response or checkpoint failed validation; other partitions can still succeed."""


class CensusAccessBlocked(Exception):
    """api.census.gov refused this client as a whole (an HTML 403 block page, e.g. Cloudflare "you have been
    blocked"), not one query: no other partition can succeed, so the source pauses instead of failing each one."""


def access_block(response):
    """Reason when ``response`` is a whole-service access block, else None. The Census API answers query
    errors (bad variable, invalid key) with its own short text/JSON bodies; only an HTML page is a block."""
    if getattr(response, "status_code", None) != 403:
        return None
    headers = getattr(response, "headers", None) or {}
    content_type = str(headers.get("Content-Type", "")).lower()
    try:
        body = (response.text or "")[:20000]
    except Exception:
        body = ""
    if "text/html" not in content_type and not body.lstrip().lower().startswith(
        "<!doctype html"
    ):
        return None
    server = headers.get("Server", "") or (
        "cloudflare" if "cloudflare" in body.lower() else "unknown"
    )
    blocked = (
        "you have been blocked" in body.lower() or "attention required" in body.lower()
    )
    return (
        f"HTTP 403 access block by {server}"
        + (' ("you have been blocked")' if blocked else "")
        + " for every api.census.gov request from this host"
    )


def normalize(body, mapping, task):
    try:
        return _normalize(body, mapping, task)
    except ValueError as exc:
        raise InvalidCensusResponse(str(exc)) from exc


def _normalize(body, mapping, task):
    if (
        isinstance(body, dict)
        and "census_shards" in body
        and set(body) <= {"census_shards", "requests", "empty_prefixes"}
    ):
        rows = [
            row
            for shard in body["census_shards"]
            for row in normalize(shard, mapping, task)
        ]
        identities = [(r["code"], r["district"], r["partner"]) for r in rows]
        if len(set(identities)) != len(identities):
            raise InvalidCensusResponse("Duplicate Census trade row across shards")
        return rows
    parser = census_port if task["scope"] == "port" else census
    args = (task["flow"], task["period"])
    return (
        parser(body, mapping, *args, task["heading"])
        if task["scope"] == "port"
        else parser(body, mapping, *args, task["scope"], task["heading"])
    )


def fetch(
    root, task, mapping, transport, key, reserve, quota, *, split=False, max_calls=4
):
    """Reserve every attempt; split timeouts into disjoint digit prefixes, at most four calls/task/run.

    Raw responses are immutable and checksummed. A checkpoint advances only after full JSON,
    dimensions and normalization validate. Reassembly is published by the caller's atomic commit.
    A refresh uses a new checkpoint after the previous successful commit removes this one.
    """
    path = root / "state/census_parts" / (task["id"] + ".json")
    signature = hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest()
    checkpoint = json.loads(path.read_text()) if path.exists() else None
    if checkpoint and checkpoint["signature"] != signature:
        raise InvalidCensusResponse("Census checkpoint query changed; review required")
    commodity = "I_COMMODITY" if task["flow"] == "imports" else "E_COMMODITY"
    heading = task["heading"]
    children = lambda prefix: [prefix + str(i) for i in range(10)]
    state = checkpoint or dict(
        signature=signature, pending=children(heading) if split else [heading], parts=[]
    )
    save = lambda: atomic_write_json(state, path)
    save()
    used = 0
    while state["pending"] and used < max_calls:
        prefix = state["pending"][0]
        width = 6 if task["scope"] == "port" else 10
        params = {
            **task["params"],
            commodity: prefix + ("*" if len(prefix) < width else ""),
            "key": key,
        }
        # Census's trade guide recommends native YEAR/MONTH predicates over the costlier time filter.
        params.pop("time", None)
        params.update(YEAR=task["period"][:4], MONTH=task["period"][5:])
        for attempt in range(2):
            if used >= max_calls:
                raise PartitionPending("Census partition work slice reached")
            reserve()
            used += 1
            try:
                response = transport(
                    collection_url(task["url"], provider="census", root=root),
                    params=params,
                    timeout=(15, 90),
                    allow_redirects=False,
                )
            except requests.ReadTimeout:
                if len(prefix) >= width:
                    raise
                state["pending"][:1] = children(prefix)
                save()
                # Yield immediately: a slow partition never consumes the whole run.
                raise PartitionPending(
                    "Census read timeout; narrower prefixes checkpointed"
                )
            if response.status_code != 429:
                break
            quota.throttled(
                retry_after(getattr(response, "headers", None))
                if attempt == 0
                else None,
                "Census HTTP 429",
            )
        if response.status_code == 204:
            if not checkpoint and prefix == heading and not state["parts"]:
                path.unlink(missing_ok=True)
                return response, path
            state.setdefault("empty_prefixes", []).append(prefix)
            state["pending"].pop(0)
            save()
            continue
        if response.status_code != 200:
            block = access_block(response)
            if block:
                raise CensusAccessBlocked(block)
            raise ValueError(f"HTTP {response.status_code}; partition retained")
        try:
            body = echoed_fields(response.json())
            if "time" not in body[0]:
                year_index, month_index = body[0].index("YEAR"), body[0].index("MONTH")
                if any(
                    f"{row[year_index]}-{str(row[month_index]).zfill(2)}"
                    != task["period"]
                    for row in body[1:]
                ):
                    raise ValueError("Census YEAR/MONTH mismatch")
                body = [body[0] + ["time"]] + [
                    row + [task["period"]] for row in body[1:]
                ]
        except (ValueError, TypeError, IndexError, KeyError) as exc:
            raise InvalidCensusResponse("Malformed Census JSON response") from exc
        if len(body) >= 50000:
            if len(prefix) >= width:
                raise InvalidCensusResponse(
                    "Census row cap at exact commodity; partition retained"
                )
            state["pending"][:1] = children(prefix)
            save()
            raise PartitionPending("Census row cap; narrower prefixes checkpointed")
        normalize(body, mapping, task)
        index = body[0].index(commodity)
        if any(not row[index].startswith(prefix) for row in body[1:]):
            raise InvalidCensusResponse("Census response outside requested prefix")
        content = json.dumps(body, separators=(",", ":")).encode()
        digest = hashlib.sha256(content).hexdigest()
        raw = f"data/raw/petroleum_trade/{digest}.json"
        atomic_write_bytes(root / raw, content)
        wire_digest = hashlib.sha256(response.content).hexdigest()
        wire = f"data/raw/petroleum_trade/{wire_digest}.json"
        atomic_write_bytes(root / wire, response.content)
        state["parts"].append(
            dict(
                file=raw,
                sha256=digest,
                prefix=prefix,
                response_file=wire,
                response_sha256=wire_digest,
                fetched_at=utc_now(),
                url=task["url"],
                params={k: v for k, v in params.items() if k != "key"},
            )
        )
        state["pending"].pop(0)
        save()
    if state["pending"]:
        raise PartitionPending("Census partition work slice reached")
    merged = None
    shards = []
    for part in state["parts"]:
        content = (root / part["file"]).read_bytes()
        if hashlib.sha256(content).hexdigest() != part["sha256"]:
            raise InvalidCensusResponse("Census checkpoint checksum mismatch")
        wire = (root / part["response_file"]).read_bytes()
        if hashlib.sha256(wire).hexdigest() != part["response_sha256"]:
            raise InvalidCensusResponse("Census wire response checksum mismatch")
        body = json.loads(content)
        shards.append(body)
        if merged is None:
            merged = [body[0]]
        if body[0] != merged[0]:
            raise InvalidCensusResponse("Census shard headers differ")
        merged.extend(body[1:])
    if merged is None:
        response = requests.Response()
        response.status_code = 204
        return response, path
    if len(shards) > 1 or state.get("empty_prefixes"):
        merged = {
            "census_shards": shards,
            "requests": state["parts"],
            "empty_prefixes": state.get("empty_prefixes", []),
        }
    normalize(merged, mapping, task)  # includes cross-shard duplicate validation
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps(merged, separators=(",", ":")).encode()
    return response, path
