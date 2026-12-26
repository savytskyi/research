"""The research tools. Chat and MCP call the same registry through ``Toolbox.call``.

A handler returns a dictionary and wraps provider values in ``policy.Data``. The toolbox applies the disclosure policy,
bounds the size and converts failures, so no handler can skip those steps. Every tool is read-only.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.research_ai import policy
from backend.research_ai.catalog import Catalog
from backend.research_ai.runner import ToolError
from backend.research_ai.series import SCHEMES, Reader

Day = Annotated[
    str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="ISO date, YYYY-MM-DD")
]
SeriesId = Annotated[str, Field(max_length=200, description=f"Series ID. {SCHEMES}")]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Filter(Arguments):
    column: str = Field(max_length=120)
    op: Literal[
        "=",
        "!=",
        "<",
        "<=",
        ">",
        ">=",
        "in",
        "not in",
        "contains",
        "is null",
        "is not null",
    ]
    value: str | float | bool | list[str | float] | None = None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[BaseModel]
    handler: Any
    timeout: int = 60
    # False: the answer describes this installation (coverage, status, schema) and holds no provider values.
    values: bool = True


@dataclass
class Context:
    access: policy.Policy
    catalog: Catalog
    series: Reader

    @property
    def core(self):
        return self.catalog.core

    @property
    def worker(self):
        return self.catalog.worker

    def permit(self, providers):
        """Refuse before reading when this client may not receive the values."""
        if blocked := self.access.blocked(providers):
            raise ToolError("denied", policy.explanation(blocked))


@dataclass
class Outcome:
    """``content`` goes to the model or client. ``local`` is the unfiltered answer for the operator's own screen."""

    ok: bool
    content: dict
    local: dict
    withheld: list
    elapsed_ms: int
    chart: dict | None = None


TOOLS = {}


def tool(description, arguments, timeout=60, values=True):
    def register(handler):
        TOOLS[handler.__name__] = Tool(
            handler.__name__, description, arguments, handler, timeout, values
        )
        return handler

    return register


def today():
    return datetime.now(timezone.utc).date()


def ago(days):
    return (today() - timedelta(days=days)).isoformat()
