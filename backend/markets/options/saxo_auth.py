"""Saxo OAuth authorization and renewal using private runtime credentials."""

from base64 import urlsafe_b64encode
from contextlib import contextmanager
from getpass import getpass
import json
from hashlib import sha256
import re
from secrets import compare_digest, token_urlsafe
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from backend.common import sealed
from backend.common.data_providers import ProviderDisabled, environment, require
from backend.common.paths import ROOT
from backend.common.testguard import under_test
from backend.storage.locks import flock

from .chain_collection import ScanDeadline
from .providers import CollectionUnavailable


def plain_http_host(hostname):
    """Loopback and LAN mDNS names may use HTTP; PKCE keeps an intercepted code unusable."""
    return hostname in {"localhost", "127.0.0.1", "::1"} or bool(
        hostname and hostname.endswith(".local")
    )


OAUTH_ERRORS = {
    "invalid_request",
    "invalid_client",
    "invalid_grant",
    "unauthorized_client",
    "unsupported_grant_type",
    "temporarily_unavailable",
}


class SaxoToken:
    def __init__(self, root, env, *, app_key=None, redirect=None):
        self.root = root
        # Preserve the implicit LIVE realm for existing environment-based setups.
        legacy_live = any(
            env.get(f"SAXO_{name}")
            for name in ("API_KEY", "LIVE_API_KEY", "ACCESS_TOKEN", "REFRESH_TOKEN")
        )
        realm = env.get("SAXO_ENVIRONMENT") or ("live" if legacy_live else "sim")
        if realm not in {"live", "sim"}:
            raise ValueError("Invalid Saxo environment")
        prefix = f"SAXO_{realm.upper()}"
        self.base = f"https://{realm}.logonvalidation.net"
        self.realm = realm
        self.path = root / "state" / f"saxo_oauth_{realm}.json"
        env_key = env.get(prefix + "_API_KEY") or env.get("SAXO_API_KEY")
        saved_key = (self._read() or {}).get("app_key")
        self.key = app_key or saved_key or env_key
        self.browser_key = self.key if self.key != env_key else None
        self.secret = None
        self.seed = None
        if self.key == env_key:
            self.secret = env.get(prefix + "_API_SECRET") or env.get("SAXO_API_SECRET")
            self.seed = env.get("SAXO_REFRESH_TOKEN")
        self.redirect = (
            env.get(prefix + "_REDIRECT_URI")
            or env.get("SAXO_REDIRECT_URI")
            or redirect
        )
        self.access = env.get("SAXO_ACCESS_TOKEN")
        self.generation = sha256(f"{self.key}:{self.seed}".encode()).hexdigest()

    def _read(self):
        return sealed.read_json(self.root, self.path.name)

    def _state(self, state):
        return state if state.get("generation") == self.generation else {}

    def configured(self):
        state = self._state(self._read() or {})
        now = time.time()
        refresh = (
            state.get("refresh_token")
            and state.get("refresh_expires_at", float("inf")) > now
        )
        return bool(
            self.access
            or self.key
            and (
                self.secret
                and self.seed
                or state.get("access_token")
                and state.get("expires_at", 0) > now
                or refresh
            )
        )

    @contextmanager
    def _locked(self, timeout):
        held = flock(self.path.with_suffix(".lock"), True, timeout)
        try:
            yield
        finally:
            held.release()

    def __call__(self, deadline, *, rejected=None):
        if not self.key:
            return self.access if rejected is None else None
        with self._locked(min(5, deadline.remaining())):
            saved = self._read() or {}
            if saved.get("app_key") and saved["app_key"] != self.key:
                return None  # The dashboard connected with a new key during this scan.
            state = self._state(saved)
            token = state.get("access_token")
            if (
                token
                and token != rejected
                and state.get("expires_at", 0) > time.time() + 30
            ):
                return token
            if not state and self.access and self.access != rejected:
                return self.access
            refresh = state.get("refresh_token") or self.seed
            verifier = state.get("code_verifier")
            if not refresh or not (verifier or self.secret):
                return None
            if state.get("refresh_expires_at", float("inf")) <= time.time():
                raise CollectionUnavailable(
                    "Saxo authorization expired. Reconnect Saxo."
                )
            fields = dict(grant_type="refresh_token", refresh_token=refresh)
            if verifier:
                fields["code_verifier"] = verifier
            return self._exchange(fields, deadline, previous=state)

    def _exchange(self, fields, deadline, *, previous):
        if under_test():
            raise RuntimeError("Use a synthetic Saxo token exchange in tests")
        require("saxo", self.root)
        authorizing = fields["grant_type"] == "authorization_code"
        timeout = min(15 if authorizing else 5, deadline.remaining())
        auth = None if fields.get("code_verifier") else (self.key, self.secret)
        try:
            with requests.post(
                self.base + "/token",
                auth=auth,
                data=fields,
                timeout=(min(5 if authorizing else 2, timeout), timeout),
                allow_redirects=False,
            ) as response:
                if not 200 <= response.status_code < 300:
                    try:
                        error = response.json().get("error")
                    except (ValueError, AttributeError):
                        error = None
                    detail = f"HTTP {response.status_code}"
                    if isinstance(error, str) and error in OAUTH_ERRORS:
                        detail += f", {error}"
                    raise CollectionUnavailable(
                        f"Saxo token exchange failed ({detail})"
                    )
                payload = response.json()
            token = payload["access_token"]
            expires = float(payload["expires_in"])
            if (
                not isinstance(token, str)
                or not token
                or not 0 < expires < float("inf")
            ):
                raise ValueError("Invalid token lifetime")
            refresh = payload.get("refresh_token") or fields.get("refresh_token")
            verifier = fields.get("code_verifier")
            updated = dict(
                generation=self.generation,
                access_token=token,
                expires_at=time.time() + expires,
                refresh_token=refresh,
                code_verifier=verifier,
            )
            if self.browser_key:
                updated["app_key"] = self.browser_key
            refresh_lifetime = payload.get("refresh_token_expires_in")
            if isinstance(
                refresh_lifetime, (int, float)
            ) and 0 < refresh_lifetime < float("inf"):
                updated["refresh_expires_at"] = time.time() + refresh_lifetime
            elif (
                "refresh_expires_at" in previous
                and refresh == previous["refresh_token"]
            ):
                updated["refresh_expires_at"] = previous["refresh_expires_at"]
        except requests.Timeout:
            raise CollectionUnavailable("Saxo token exchange timed out") from None
        except requests.ConnectionError:
            raise CollectionUnavailable(
                "Saxo token endpoint could not be reached"
            ) from None
        except (requests.RequestException, KeyError, TypeError, ValueError):
            raise CollectionUnavailable(
                "Saxo token response could not be read"
            ) from None
        try:
            sealed.write_json(self.root, self.path.name, updated)
        except (OSError, sealed.SealError):
            raise CollectionUnavailable("Saxo session could not be saved") from None
        return token

    def start_authorization(self, *, browser=False):
        redirect = urlsplit(self.redirect or "")
        if (
            not self.key
            or redirect.scheme not in {"http", "https"}
            or not redirect.netloc
            or redirect.username
            or redirect.password
            or redirect.query
            or redirect.fragment
            or redirect.scheme == "http"
            and not plain_http_host(redirect.hostname)
        ):
            raise ValueError("Configure a Saxo app key and its registered redirect URI")
        if browser and not redirect.path.endswith("/api/saxo/oauth/callback"):
            raise ValueError(
                "The Saxo app redirect must end in /api/saxo/oauth/callback."
            )
        state = token_urlsafe(32)
        verifier = token_urlsafe(32) if not self.secret else None
        params = dict(
            client_id=self.key,
            redirect_uri=self.redirect,
            response_type="code",
            state=state,
        )
        if verifier:
            params.update(
                code_challenge_method="S256",
                code_challenge=urlsafe_b64encode(sha256(verifier.encode()).digest())
                .decode()
                .rstrip("="),
            )
        return dict(
            url=self.base + "/authorize?" + urlencode(params),
            state=state,
            verifier=verifier,
            redirect=self.redirect,
            app_key=self.key,
            realm=self.realm,
        )

    def finish_authorization(self, code, verifier, redirect):
        fields = dict(grant_type="authorization_code", code=code, redirect_uri=redirect)
        if verifier:
            fields.update(client_id=self.key, code_verifier=verifier)
        with self._locked(5):
            self._exchange(fields, ScanDeadline(20), previous={})

    def authorize(self):
        attempt = self.start_authorization()
        redirect = urlsplit(attempt["redirect"])
        state = attempt["state"]
        print(attempt["url"])
        callback = urlsplit(getpass("Paste the full Saxo redirect URL here: ").strip())
        query = parse_qs(callback.query)
        code, echoed = query.get("code", []), query.get("state", [])
        if (
            callback._replace(query="", fragment="") != redirect
            or callback.fragment
            or len(echoed) != 1
            or not re.fullmatch(r"[A-Za-z0-9_-]+", echoed[0])
            or not compare_digest(state, echoed[0])
            or len(code) != 1
        ):
            raise ValueError("Saxo redirect or authorization state did not match")
        self.finish_authorization(code[0], attempt["verifier"], attempt["redirect"])
        print("Saxo authorization saved in private runtime state.")


def browser_command(action, payload, root=ROOT):
    env = environment(root)
    if action == "finish":
        env["SAXO_ENVIRONMENT"] = payload["realm"]
    token = SaxoToken(
        root, env, app_key=payload.get("app_key"), redirect=payload.get("redirect")
    )
    if action == "status":
        return dict(
            connected=token.configured(), hasKey=bool(token.key), realm=token.realm
        )
    require("saxo", root)
    if action == "start":
        if not token.key:
            raise ValueError("Enter your Saxo API key.")
        if not token.redirect:
            raise ValueError(
                "Open the dashboard on localhost or use its registered HTTPS address to connect to Saxo."
            )
        return token.start_authorization(browser=True)
    if action == "finish":
        token.finish_authorization(
            payload["code"], payload["verifier"], payload["redirect"]
        )
        return None
    raise ValueError("Unknown Saxo authorization operation")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 1:
            SaxoToken(ROOT, environment(ROOT)).authorize()
        else:
            data = browser_command(sys.argv[1], json.load(sys.stdin))
            print(json.dumps({"ok": True, "data": data}))
    except (CollectionUnavailable, ProviderDisabled, ValueError) as error:
        if len(sys.argv) == 1:
            raise SystemExit(str(error)) from None
        print(json.dumps({"ok": False, "status": 400, "error": str(error)}))
