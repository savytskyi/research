"""Allow safe local reasons, never serialize request bodies or headers."""

import re


def diagnostic(exc, platform, ent=None, window=None, key=None):
    reason = str(exc)
    if isinstance(key, str) and key:
        reason = reason.replace(key, "[redacted]")
    reason = re.sub(
        r"""(?ix)(["']?(?:x-key|api[_-]?key|token)["']?\s*[:=]\s*)(["'])(.*?)\2""",
        r"\1[redacted]",
        reason,
    )
    reason = re.sub(r"(?i)authorization[^\n,;]*", "authorization=[redacted]", reason)
    reason = re.sub(
        r"(?i)(x-key|authorization|api[_-]?key|token)([\s:=]+)[^\s,;]+",
        r"\1\2[redacted]",
        reason,
    )
    reason = re.sub(r"https?://[^\s]+", "[URL omitted]", reason)
    # Unknown exceptions may embed upstream payloads; only our controlled errors
    # and local normalization errors carry messages.
    from backend.collectors.gie.client import GieError

    if not isinstance(exc, (GieError, ValueError, TypeError)):
        reason = "Local collection operation failed"
    from backend.common.common import utc_now

    return dict(
        at=utc_now(),
        type=type(exc).__name__,
        category=getattr(
            exc,
            "category",
            "normalization"
            if isinstance(exc, (ValueError, TypeError))
            else "collection",
        ),
        reason=reason[:300],
        http_status=getattr(exc, "http_status", None),
        endpoint=f"https://{platform}.gie.eu/api" + ("/about" if ent is None else ""),
        dataset=ent["id"] if ent else None,
        params=ent["params"] if ent else None,
        window=window,
        cached_data_retained=True,
    )
