"""Recovery configuration (config/recovery.json), source adapters and failure classification."""

from importlib import import_module
import json
from pathlib import Path
import re
from backend.common.paths import ROOT
from backend.recovery import RecoveryError as RecoveryError

CONFIG = "config/recovery.json"

# Failure reasons shown on the page. Access blocks need a person; the rest may clear on their own.
REASONS = {
    "captcha": "CAPTCHA / human verification",
    "cloudflare": "Cloudflare challenge",
    "http_401": "HTTP 401 (login required)",
    "http_403": "HTTP 403 (access blocked)",
    "http_404": "HTTP 404 (not found / expired link)",
    "http_429": "HTTP 429 (rate limited)",
    "http_5xx": "Server error (HTTP 5xx)",
    "timeout": "Timeout",
    "tls": "TLS / certificate error",
    "connection": "Connection failed",
    "html_instead_of_file": "Download page instead of file",
    "not_discovered": "Report link not found",
    "discovery_blocked": "Index pages blocked",
    "wrong_report": "Wrong report",
    "wrong_period": "Wrong reporting period",
    "ambiguous_period": "Choose the reporting month",
    "invalid_file": "Invalid / corrupt file",
    "unsupported_type": "Unsupported file type",
    "duplicate": "Duplicate file",
    "revision_conflict": "Report already stored",
    "parse_failure": "Parsing failure",
    "validation_failure": "Validation failure",
    "publication_failure": "Publication failure",
    "interrupted": "Processing interrupted",
    "disabled": "Provider collection disabled",
    "error": "Other error",
}
BLOCKING = {
    "captcha",
    "cloudflare",
    "http_401",
    "http_403",
    "http_429",
    "discovery_blocked",
    "html_instead_of_file",
}


def classify(error, http_status=None):
    """Failure reason code for an exception or message (and optional HTTP status)."""
    text = str(error or "").lower()
    if any(
        word in text
        for word in (
            "captcha",
            "recaptcha",
            "hcaptcha",
            "human verification",
            "verify you are human",
        )
    ):
        return "captcha"
    if any(
        word in text
        for word in ("cloudflare", "cf-chl", "just a moment", "attention required")
    ):
        return "cloudflare"
    status = http_status or getattr(
        getattr(error, "response", None), "status_code", None
    )
    if status is None:
        match = (
            re.search(
                r"(?:http(?: error)?|error:|status(?: code)?)[\s:]*([45]\d\d)\b", text
            )
            or re.search(r"\b([45]\d\d) (?:client|server) error", text)
            or re.search(
                r"\b(40[134]|429|5\d\d) (?:forbidden|not found|unauthorized|too many)",
                text,
            )
        )
        status = int(match[1]) if match else None
    if status:
        status = int(status)
        if status in (401, 403, 404, 429):
            return f"http_{status}"
        if status >= 500:
            return "http_5xx"
    if "paused" in text and "discovery" in text:
        return "discovery_blocked"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "ssl" in text or "certificate" in text:
        return "tls"
    if "expected pdf" in text or "error page" in text or "<html" in text:
        return "html_instead_of_file"
    if any(
        word in text
        for word in (
            "connection refused",
            "connection reset",
            "name or service not known",
            "nodename nor servname",
            "failed to establish",
            "could not resolve",
        )
    ):
        return "connection"
    return "error"


def stage_for(error):
    """Collector failures that are about content rather than transport."""
    text = str(error or "").lower()
    if any(
        word in text
        for word in (
            "layout",
            "parse",
            "table",
            "reconcile",
            "column",
            "header",
            "missing;",
            "checksum",
            "validation",
        )
    ):
        return "parsing"
    return "download"


def load_config(root=ROOT):
    return json.loads((Path(root) / CONFIG).read_text(encoding="utf-8"))


def report_spec(config, source, report):
    return next(
        (
            r
            for r in config["reports"]
            if r["source"] == source and r["report"] == report
        ),
        None,
    )


def tracking_spec(config, source):
    return next((r for r in config["tracking"] if r["source"] == source), None)


def adapter(spec):
    """Instantiate the adapter named 'module:Class' in a report spec."""
    module, name = spec["adapter"].split(":")
    return getattr(import_module(module), name)(spec)
