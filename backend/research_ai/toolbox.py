"""The toolbox: one entry point for chat and MCP that validates, runs, filters and bounds every tool call."""

import asyncio
import logging
import time

from pydantic import ValidationError

from backend.research_ai import policy
from backend.research_ai.documents import fit
from backend.research_ai.plugin_tools import plugin_tools
from backend.research_ai.policy import Data
from backend.research_ai.runner import ToolError
from backend.research_ai.series import Reader
from backend.research_ai.sql_guard import QueryRejected
from backend.research_ai.tools import archives, discovery, markets, queries, timeseries  # noqa: F401 - they register
from backend.research_ai.tools.registry import TOOLS, Context, Outcome

log = logging.getLogger("research_ai")
RESULT_BYTES = 40_000
LOCAL_BYTES = 80_000
CHART_POINTS = 6_000


class Toolbox:
    def __init__(self, catalog):
        self.catalog = catalog
        self.series = Reader(catalog)

    async def tools(self):
        """Core tools plus those of installed plugins, so a removed plugin disappears on the next listing."""
        return {
            **TOOLS,
            **{t.name: t for t in plugin_tools(await self.catalog.plugins())},
        }

    async def call(self, name, arguments, access, chart_points=0):
        """Run one tool. ``chart_points`` > 0 returns thinned chart data to a client that draws its own charts."""
        started = time.perf_counter()

        def outcome(ok, content, local, withheld=(), chart=None):
            elapsed = round((time.perf_counter() - started) * 1000)
            return Outcome(ok, content, local, list(withheld), elapsed, chart)

        def failure(kind, message):
            body = dict(error=kind, message=message)
            return outcome(False, body, body)

        try:
            chosen = (await self.tools()).get(name)
            if not chosen:
                raise ToolError("invalid", f"Unknown tool {name}")
            parsed = chosen.arguments.model_validate(arguments or {})
            async with asyncio.timeout(chosen.timeout):
                raw = await chosen.handler(
                    Context(access, self.catalog, self.series), parsed
                )
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}"
                for e in error.errors()[:5]
            )
            return failure("invalid", f"Invalid arguments. {problems}")
        except QueryRejected as error:
            return failure("invalid", str(error))
        except ToolError as error:
            return failure(error.kind, str(error))
        except TimeoutError:
            return failure(
                "timeout",
                f"{name} did not finish within {chosen.timeout} seconds. Ask for less.",
            )
        except Exception as error:
            log.exception("%s failed", name)
            return failure(
                "internal",
                f"{name} failed ({type(error).__name__}). The problem was logged.",
            )
        if chosen.values and not contains_data(raw):
            # A tool that forgot to name its providers must not disclose anything.
            raw = dict(result=Data(raw, (policy.MIXED,)))
        chart = raw.pop("chart", None)
        everything = policy.Policy()
        local = everything.apply(raw)[0]
        content, withheld = access.apply(raw)
        if chart and chart_points:
            shared, chart_withheld = access.apply(chart)
            withheld = sorted({*withheld, *chart_withheld})
            content["chart"] = thin(shared, chart_points)
        if withheld:
            content["disclosure"] = policy.explanation(withheld)
        content, cuts = fit(content, RESULT_BYTES)
        if cuts:
            content["truncated_lists"] = cuts
        return outcome(
            True,
            content,
            fit(local, LOCAL_BYTES)[0],
            withheld,
            chart and everything.apply(chart)[0],
        )


def thin(chart, points):
    """Evenly spaced observations, always with the latest one."""
    datasets = {}
    for key, data in chart["datasets"].items():
        if times := data.get("time"):
            step = -(-len(times) // points)
            if step > 1:
                kept = range((len(times) - 1) % step, len(times), step)
                data = dict(
                    data,
                    time=[times[i] for i in kept],
                    value=[data["value"][i] for i in kept],
                    thinned_from=len(times),
                )
        datasets[key] = data
    return dict(chart, datasets=datasets)


def contains_data(node):
    if isinstance(node, Data):
        return True
    items = (
        node.values()
        if isinstance(node, dict)
        else node
        if isinstance(node, (list, tuple))
        else ()
    )
    return any(contains_data(item) for item in items)
