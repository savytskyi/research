"""Credential masking for request diagnostics and structured logs."""

import os
import re

_QUERY = re.compile(
    r"""(?i)((?:api[_-]?key|access[_-]?token|token|key|secret|password|passwd|signature|sig)=)([^&\s"']+)"""
)
_HEADER = re.compile(
    r"""(?i)(?<![?&\w-])(authorization|x-api-key|api-key|(?:set-)?cookie)(["']?\s*[:=]\s*)("[^"\r\n]*"|'[^'\r\n]*'|[^\r\n]+)"""
)
_ENV_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)


def _mask_header(match):
    name, delimiter, value = match.groups()
    quote = value[0] if value.startswith(('"', "'")) else ""
    return f"{name}{delimiter}{quote}***{quote}"


def redact_sensitive_text(value, secrets=(), *, include_environment=False):
    """Mask sensitive URL/header values and explicitly supplied credentials."""
    text = str(value)
    values = {str(secret) for secret in secrets if secret}
    if include_environment:
        values.update(
            v for k, v in os.environ.items() if _ENV_NAME.search(k) and len(v) >= 8
        )
    for secret in sorted(values, key=len, reverse=True):
        text = text.replace(secret, "***")
    text = _HEADER.sub(_mask_header, text)
    return _QUERY.sub(r"\1***", text)
