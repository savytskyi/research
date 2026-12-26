"""Bounded access to the two data paths: the worker process and the dashboard's read-only API."""

import asyncio
import json
import os
import sys
import time

import httpx2

from backend.common.paths import CHECKOUT

MAX_WORKERS = 2
MAX_RESPONSE = 32 * 2**20


class ToolError(Exception):
    """An expected failure. ``kind``: invalid, unavailable, busy, timeout, denied, query or internal."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class Worker:
    """Runs worker.py operations. Each is one process that is killed at its deadline or on cancellation."""

    def __init__(self, limit=MAX_WORKERS):
        self._slots = asyncio.Semaphore(limit)

    async def run(self, operation, timeout=45, **arguments):
        try:
            async with asyncio.timeout(40):
                await self._slots.acquire()
        except TimeoutError:
            raise ToolError(
                "busy", "Other research queries are running. Try again shortly."
            ) from None
        try:
            return await self._run(operation, timeout, arguments)
        finally:
            self._slots.release()

    async def _run(self, operation, timeout, arguments):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "backend.research_ai.worker",
            operation,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=CHECKOUT,
            env=worker_environment(),
        )
        try:
            async with asyncio.timeout(timeout):
                out, _ = await process.communicate(json.dumps(arguments).encode())
        except TimeoutError:
            raise ToolError(
                "timeout",
                f"The read took longer than {timeout} seconds. Narrow the dates, instruments or columns.",
            ) from None
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        try:
            answer = json.loads(out)
        except ValueError:
            raise ToolError(
                "internal",
                "The data reader stopped unexpectedly, possibly at its memory limit.",
            ) from None
        if not answer["ok"]:
            raise ToolError(answer["kind"], answer["error"])
        return answer["result"]


def worker_environment():
    """The storage locations a reader needs, without any credential."""
    from backend.common.redaction import _ENV_NAME

    return {k: v for k, v in os.environ.items() if not _ENV_NAME.search(k)}


class Core:
    """GET requests to the dashboard API of this installation."""

    def __init__(self, base=None, transport=None):
        self.base = base or os.environ.get("SR_AI_CORE_URL") or "http://127.0.0.1:5310"
        self._client = httpx2.AsyncClient(
            base_url=self.base,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        )

    async def get(self, path, params=None, timeout=40):
        params = {k: str(v) for k, v in (params or {}).items() if v is not None}
        try:
            return await self._get(path, params, timeout)
        except ToolError as error:
            if "busy" not in str(error):
                raise
        await asyncio.sleep(2)
        return await self._get(path, params, timeout)

    async def _get(self, path, params, timeout):
        try:
            async with asyncio.timeout(timeout):
                response = await self._client.get(path, params=params, timeout=timeout)
        except TimeoutError:
            raise ToolError(
                "timeout", f"{path} did not answer within {timeout} seconds"
            ) from None
        except httpx2.HTTPError as error:
            raise ToolError(
                "unavailable",
                f"The dashboard API is not reachable ({type(error).__name__})",
            ) from None
        if len(response.content) > MAX_RESPONSE:
            raise ToolError(
                "invalid", "The response is too large. Use a narrower tool."
            )
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200:
            message = body.get("error") if isinstance(body, dict) else None
            kind = (
                "invalid" if response.status_code in (400, 404, 422) else "unavailable"
            )
            raise ToolError(
                kind, str(message or f"{path} answered {response.status_code}")[:400]
            )
        return body

    async def close(self):
        await self._client.aclose()


class Cache:
    """Recent answers of slow, shared reads. Concurrent callers wait for one computation."""

    def __init__(self):
        self._values, self._locks = {}, {}

    async def get(self, key, ttl, produce):
        async with self._locks.setdefault(key, asyncio.Lock()):
            found = self._values.get(key)
            if found and time.monotonic() - found[0] < ttl:
                return found[1]
            value = await produce()
            if len(self._values) > 64:
                oldest = min(self._values, key=lambda k: self._values[k][0])
                self._values.pop(oldest)
            self._values[key] = (time.monotonic(), value)
            return value

    def clear(self):
        self._values.clear()
