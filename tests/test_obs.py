"""Structured operational logs: HTTP instrumentation loaded into step processes, retries and summaries."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/limited"):
            self.send_response(429)
            self.send_header("Retry-After", "30")
            body = b"slow down"
        else:
            self.send_response(200)
            self.send_header("X-RateLimit-Limit", "100")
            self.send_header("X-RateLimit-Remaining", "50")
            body = b"x" * 1000
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_step_processes_log_rate_limits_errors_and_host_summaries(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    code = f'''
import requests, urllib.request, urllib.error
for _ in range(3):
    requests.get("{base}/ok?api_key=SECRETVALUE123")
requests.get("{base}/limited")
urllib.request.urlopen("{base}/ok").read()
try:
    requests.get("http://127.0.0.1:1/refused", timeout=2)
except Exception:
    pass
'''
    logs = tmp_path / "logs"
    env = dict(
        os.environ,
        SR_LOG_DIR=str(logs),
        PYTHONPATH=os.pathsep.join((str(ROOT / "backend/common/obs_boot"), str(ROOT))),
        SR_RUN_ID="r1",
        SR_STEP="demo",
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    server.shutdown()
    assert out.returncode == 0, out.stderr
    events = [
        json.loads(line)
        for f in logs.glob("http-*.jsonl")
        for line in f.read_text().splitlines()
    ]
    kinds = [e["kind"] for e in events]
    assert kinds.count("http.rate_limited") == 1
    limited = next(e for e in events if e["kind"] == "http.rate_limited")
    assert (
        limited["status"] == 429
        and limited["rate_limit"]["retry-after"] == "30"
        and limited["run_id"] == "r1"
    )
    assert any(
        e["kind"] == "http.request" and e.get("error_type") for e in events
    )  # connection refused
    summary = [e for e in events if e["kind"] == "http.summary"]
    assert summary and summary[-1]["hosts"]["127.0.0.1"]["requests"] == 6
    assert summary[-1]["hosts"]["127.0.0.1"]["status"]["200"] == 4
    assert "SECRETVALUE123" not in json.dumps(events)
    assert not any(
        e["kind"] == "http.request" and e.get("status") == 200 for e in events
    )  # ordinary: summary only


def test_http_and_log_diagnostics_share_credential_masking(monkeypatch):
    from backend.common.redaction import redact_sensitive_text
    from backend.common.obs import redact

    monkeypatch.setenv("TEST_API_TOKEN", "environment-credential")
    text = (
        "https://example.test/items?api-key=url-credential&query=read\n"
        "Authorization: Digest username=user password=header-credential\n"
        "Cookie: first=cookie-credential; second=second-credential\n"
        '{"Authorization": "Bearer quoted-credential", "result": "ok"}\n'
        "explicit-credential environment-credential"
    )
    masked = redact_sensitive_text(text, ["explicit-credential"])
    logged = redact(text)
    for value in (
        "url-credential",
        "header-credential",
        "cookie-credential",
        "second-credential",
        "quoted-credential",
    ):
        assert value not in masked and value not in logged
    assert "explicit-credential" not in masked
    assert "environment-credential" not in logged
    assert "&query=read" in masked and '"result": "ok"' in logged


def test_step_processes_refuse_retired_fred_and_alfred_hosts_before_sending(tmp_path):
    """Any client in a scheduled step: no FRED or ALFRED request leaves the process."""
    code = """
import requests, urllib.request
hosts = ("api.stlouisfed.org", "fred.stlouisfed.org", "alfred.stlouisfed.org")
for host in hosts:
    for fetch in (requests.get, urllib.request.urlopen):
        try:
            fetch(f"https://{host}/fred/series/observations?series_id=DGS10")
        except Exception as error:
            print(type(error).__name__)
"""
    logs = tmp_path / "logs"
    env = dict(
        os.environ,
        SR_LOG_DIR=str(logs),
        PYTHONPATH=os.pathsep.join((str(ROOT / "backend/common/obs_boot"), str(ROOT))),
        SR_RUN_ID="r1",
        SR_STEP="demo",
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["RetiredProviderError"] * 6
    events = [
        line for f in logs.glob("http-*.jsonl") for line in f.read_text().splitlines()
    ]
    assert not any("stlouisfed" in line for line in events)
