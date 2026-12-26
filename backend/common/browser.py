"""Route CAPTCHA-protected hosts through a person-verified Chrome session.

At sync start the runner opens a dedicated Chrome profile with the configured
pages (config/browser_sessions.json). A person passes any CAPTCHA there. Later
requests to those hosts are made by that browser tab (in-page fetch), so they
carry the browser's own verified session. Nothing is solved or bypassed here:
an unsolved challenge still comes back as the challenge page and collectors
reject it as before. Without the browser, requests go out directly as usual.
"""

import base64
import json
from pathlib import Path
import subprocess
import time
import urllib.parse
import urllib.request

import requests
from requests.structures import CaseInsensitiveDict
from backend.common.paths import ROOT

from backend.common.data_providers import collection_url, enabled, provider_for_url

CONFIG = ROOT / "config/browser_sessions.json"
PROFILE = ROOT / "state/chrome_profile"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_available = (0.0, False)


def hosts():
    return json.loads(CONFIG.read_text())["hosts"] if CONFIG.exists() else {}


def _devtools(path, method="GET", timeout=2):
    # Chrome records the port it chose in our own profile, so this never reaches
    # another tool's debuggable Chrome (some run one on 9222).
    port = int((PROFILE / "DevToolsActivePort").read_text().split()[0])
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def available():
    global _available
    checked, ok = _available
    if time.monotonic() - checked > 30:
        try:
            _devtools("/json/version", timeout=1)
            ok = True
        except (OSError, IndexError, ValueError):
            ok = False
        _available = (time.monotonic(), ok)
    return ok


def handles(url):
    return urllib.parse.urlsplit(url).hostname in hosts() and available()


def open_challenges():
    """Open every configured start page for the person; never waits for them."""
    pages = [
        page
        for page in hosts().values()
        if (provider := provider_for_url(page)) is None or enabled(provider)
    ]
    if not pages:
        return False
    if available():
        for page in pages:
            _devtools("/json/new?" + urllib.parse.quote(page, safe=""), method="PUT")
        return True
    if not Path(CHROME).exists():
        return False
    # Chrome refuses remote debugging on the default profile; this one persists
    # verified sessions between syncs.
    subprocess.Popen(
        [
            CHROME,
            "--remote-debugging-port=0",
            f"--user-data-dir={PROFILE}",
            "--no-first-run",
            "--no-default-browser-check",
            *pages,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    global _available
    _available = (0.0, False)
    return True


def _tab(host):
    for target in _devtools("/json/list"):
        if (
            target.get("type") == "page"
            and urllib.parse.urlsplit(target.get("url", "")).hostname == host
        ):
            return target
    target = _devtools(
        "/json/new?" + urllib.parse.quote(hosts()[host], safe=""), method="PUT"
    )
    time.sleep(5)  # let the start page establish its origin before fetching from it
    return target


FETCH = """(async () => {
  const r = await fetch(%s, {credentials: 'include', redirect: 'follow'});
  const b = new Uint8Array(await r.arrayBuffer());
  let s = ''; for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
  return {status: r.status, url: r.url, headers: [...r.headers.entries()], body: btoa(s)};
})()"""


def get(url, params=None, timeout=90):
    collection_url(url)
    """Fetch through the verified tab; returns a requests.Response."""
    import websocket

    url = requests.Request("GET", url, params=params).prepare().url
    try:
        target = _tab(urllib.parse.urlsplit(url).hostname)
        # requests' timeout bounds each read; this bounds the whole fetch, so allow more.
        ws = websocket.create_connection(
            target["webSocketDebuggerUrl"],
            timeout=max(timeout, 120),
            suppress_origin=True,
        )
        try:
            ws.send(
                json.dumps(
                    {
                        "id": 1,
                        "method": "Runtime.evaluate",
                        "params": {
                            "expression": FETCH % json.dumps(url),
                            "awaitPromise": True,
                            "returnByValue": True,
                        },
                    }
                )
            )
            while True:
                message = json.loads(ws.recv())
                if message.get("id") == 1:
                    break
        finally:
            ws.close()
    except (OSError, websocket.WebSocketException, KeyError) as error:
        raise requests.ConnectionError(
            f"Browser session request failed: {error}"
        ) from None
    result = message.get("result", {})
    if "exceptionDetails" in result or "error" in message:
        detail = result.get("exceptionDetails", {}).get("exception", {}).get(
            "description"
        ) or message.get("error")
        raise requests.ConnectionError(f"Browser session fetch failed: {detail}")
    value = result["result"]["value"]
    response = requests.Response()
    response.status_code, response.url = value["status"], value["url"]
    response.headers = CaseInsensitiveDict(value["headers"])
    response._content = base64.b64decode(value["body"])
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    return response
