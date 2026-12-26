"""Select from and bound JSON documents, so a large API response becomes a small answer that says what it left out."""

import json
import math

from backend.research_ai.runner import ToolError


def size(value):
    return len(json.dumps(value, ensure_ascii=False, default=str))


def at_path(document, path):
    node = document
    for part in filter(None, (path or "").split(".")):
        try:
            node = node[int(part)] if isinstance(node, list) else node[part]
        except (KeyError, IndexError, ValueError, TypeError):
            options = (
                list(node)[:40]
                if isinstance(node, dict)
                else f"0 to {len(node) - 1}"
                if isinstance(node, list)
                else "none"
            )
            raise ToolError(
                "invalid", f"No {part!r} in path {path!r}. Available: {options}"
            ) from None
    return node


def outline(node, depth=2):
    """Keys and sizes instead of values."""
    if isinstance(node, dict):
        if depth == 0:
            return f"object with {len(node)} keys"
        return {
            key: outline(value, depth - 1) for key, value in list(node.items())[:60]
        }
    if isinstance(node, list):
        first = node[0] if node else None
        fields = (
            list(first)[:40]
            if isinstance(first, dict)
            else type(first).__name__
            if node
            else None
        )
        return dict(rows=len(node), fields=fields)
    return node if size(node) < 200 else f"text of {len(str(node))} characters"


def field(row, name):
    """A column of a row. A dotted name reaches into nested objects and lists."""
    if isinstance(row, dict) and name in row:
        return row[name]
    for part in name.split("."):
        if isinstance(row, dict):
            row = row.get(part)
        elif isinstance(row, list) and part.isdigit() and int(part) < len(row):
            row = row[int(part)]
        else:
            return None
    return row


def number(value):
    """Exact amounts arrive as decimal text. They compare and sort as numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        found = float(value)
    except ValueError:
        return None
    return found if math.isfinite(found) else None


def matches(row, item):
    value, op, target = field(row, item["column"]), item["op"], item.get("value")
    if op in ("is null", "is not null"):
        return (value is None) == (op == "is null")
    if value is None:
        return False
    if op == "contains":
        return str(target).lower() in json.dumps(value, ensure_ascii=False).lower()
    if op in ("in", "not in"):
        return (value in (target or [])) == (op == "in")
    if isinstance(value, bool):
        value, target = str(value).lower(), str(target).lower()
    elif number(value) is not None and number(target) is not None:
        value, target = number(value), number(target)
    else:
        value, target = str(value), str(target)
    return {
        "=": value == target,
        "!=": value != target,
        "<": value < target,
        "<=": value <= target,
        ">": value > target,
        ">=": value >= target,
    }[op]


def select(
    document,
    path=None,
    filters=(),
    fields=None,
    order_by=None,
    descending=False,
    offset=0,
    limit=50,
):
    node = at_path(document, path)
    if not isinstance(node, list):
        if filters or order_by:
            raise ToolError(
                "invalid",
                f"Filters need a list. Set path. Structure: {json.dumps(outline(node, 1))[:1500]}",
            )
        if fields and isinstance(node, dict):
            node = {key: node.get(key) for key in fields}
        if size(node) > 24_000:
            return dict(
                path=path or "",
                structure=outline(node),
                hint="Large document: set path to one of these parts",
            )
        return dict(path=path or "", value=node)
    rows = [row for row in node if all(matches(row, item) for item in filters)]
    if order_by:

        def key(row):
            value = field(row, order_by)
            amount = number(value)
            return amount is None, amount or 0, str(value)

        # Rows without a value come last in both directions.
        known = [row for row in rows if field(row, order_by) is not None]
        missing = [row for row in rows if field(row, order_by) is None]
        rows = sorted(known, key=key, reverse=descending) + missing
    page = rows[offset : offset + limit]
    if fields:
        page = [
            {f: field(row, f) for f in fields} if isinstance(row, dict) else row
            for row in page
        ]
    more = offset + len(page) < len(rows)
    return dict(
        path=path or "",
        total_rows=len(node),
        matching_rows=len(rows),
        rows=page,
        next_offset=offset + len(page) if more else None,
    )


def fit(value, budget):
    """Shorten the longest lists until the document fits, and record each cut."""
    cuts = {}
    if size(value) <= budget:
        return value, cuts
    value = json.loads(json.dumps(value, ensure_ascii=False, default=str))
    for _ in range(60):
        if size(value) <= budget:
            break
        largest = None
        stack = [("", value)]
        while stack:
            path, node = stack.pop()
            if isinstance(node, list) and len(node) > 1:
                weight = size(node)
                # Prefer the innermost large list, so one long column does not remove its parents.
                if largest is None or weight > largest[0] * 0.6:
                    largest = (weight, path, node)
            items = (
                node.items()
                if isinstance(node, dict)
                else enumerate(node)
                if isinstance(node, list)
                else ()
            )
            stack.extend(
                (f"{path}.{key}".strip("."), child)
                for key, child in items
                if isinstance(child, (dict, list))
            )
        if largest is None:
            break
        _, path, node = largest
        cuts.setdefault(path, dict(total=len(node)))
        del node[max(1, len(node) // 2) :]
        cuts[path]["returned"] = len(node)
    if size(value) > budget:
        value = dict(
            structure=outline(value), hint="The answer was too large. Ask for less."
        )
    return value, cuts
