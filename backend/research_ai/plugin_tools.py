"""Research tools declared by installed plugins (the ``aiResearch`` block of research-plugin.json, docs/plugins.md)."""

from typing import Literal, Optional

from pydantic import Field, create_model

from backend.research_ai.catalog import plugin_tool_name
from backend.research_ai.documents import at_path, select
from backend.research_ai.policy import MIXED, Data
from backend.research_ai.tools.registry import Arguments, Filter, Tool

TYPES = {"string": str, "integer": int, "number": float, "boolean": bool}


def plugin_tools(plugins):
    found = []
    for plugin in plugins:
        for item in plugin["aiResearch"].get("tools", []):
            found.append(build(plugin, item))
    return found


def build(plugin, item):
    name = plugin_tool_name(plugin["id"], item["id"])
    fields = {}
    for key, spec in (item.get("params") or {}).items():
        kind = Literal[tuple(spec["enum"])] if spec.get("enum") else TYPES[spec["type"]]
        required = spec.get("required")
        limits = dict(max_length=200) if kind is str else {}
        fields[key] = (
            kind if required else Optional[kind],
            Field(
                ... if required else None, description=spec.get("description"), **limits
            ),
        )
    # Every plugin answer can be narrowed the same way as a research view.
    fields |= dict(
        path=(
            Optional[str],
            Field(
                item.get("path"),
                max_length=200,
                description="Dotted path to one part of the answer",
            ),
        ),
        filters=(
            list[Filter],
            Field([], max_length=8, description="Filters on the rows at path"),
        ),
        fields=(
            Optional[list[str]],
            Field(None, max_length=40, description="Only these fields"),
        ),
        order_by=(Optional[str], None),
        descending=(bool, False),
        limit=(int, Field(50, ge=1, le=500)),
        offset=(int, Field(0, ge=0)),
    )
    arguments = create_model(f"Plugin_{name}", __base__=Arguments, **fields)
    providers = tuple(item.get("providers") or (MIXED,))
    declared = set(item.get("params") or {})

    async def handler(ctx, a):
        if not item.get("metadata"):
            ctx.permit(providers)
        given = a.model_dump()
        params = {k: v for k, v in given.items() if k in declared and v is not None} | (
            item.get("fixed") or {}
        )
        params = {
            k: str(v).lower() if isinstance(v, bool) else v for k, v in params.items()
        }
        path = f"/api/plugins/v1/{plugin['id']}/data/{item['endpoint']}"
        document = await ctx.catalog.cache.get(
            f"{path}?{sorted(params.items())}",
            60,
            lambda: ctx.core.get(path, params, timeout=60),
        )
        result = select(
            document,
            given["path"],
            given["filters"],
            given["fields"],
            given["order_by"],
            given["descending"],
            given["offset"],
            given["limit"],
        )
        # Totals and dates beside the rows, for example the count behind one page of incidents.
        context = {key: at_path(document, key) for key in item.get("include", [])}
        if context:
            result["context"] = context
        return dict(
            plugin=plugin["name"],
            notes=item.get("notes", []),
            page=item.get("page"),
            result=result if item.get("metadata") else Data(result, providers),
        )

    description = f"{item['description']} (plugin: {plugin['name']})"
    return Tool(
        name,
        description,
        arguments,
        handler,
        timeout=70,
        values=not item.get("metadata"),
    )
