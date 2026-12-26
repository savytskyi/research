"""AI Research state: settings, conversations, MCP tokens and the audit log in one small SQLite file.

API keys are not here. They are application settings (config/app_settings.json) and stay sealed.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

from backend.common.paths import ROOT
from backend.common.common import utc_now

FILE = "state/research_ai/research_ai.sqlite"
AUDIT_ROWS = 5_000
TOKEN_PREFIX = "sr_mcp_"
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, provider TEXT, model TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL, created_at TEXT NOT NULL, content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS tokens (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT NOT NULL UNIQUE, channel TEXT NOT NULL, scope TEXT NOT NULL,
    created_at TEXT NOT NULL, expires_at TEXT, last_used_at TEXT, revoked_at TEXT);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, client TEXT NOT NULL, tool TEXT NOT NULL, arguments TEXT NOT NULL,
    ok INTEGER NOT NULL, error TEXT, elapsed_ms INTEGER, withheld TEXT);
"""


class ProviderSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A key alone does not enable its provider: it may be in the environment for another purpose.
    enabled: bool = False
    base_url: str | None = Field(None, max_length=300)
    models: list[str] = Field(default=[], max_length=50)
    # The model runs on this computer or private network, so its answers are not external disclosure.
    local: bool = False


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_enabled: bool = True
    mcp_enabled: bool = False
    providers: dict[str, ProviderSettings] = {}
    default_provider: str | None = None
    default_model: str | None = Field(None, max_length=200)
    retention_days: int = Field(180, ge=0, le=3650)
    max_tool_calls: int = Field(20, ge=1, le=60)
    max_output_tokens: int = Field(8_000, ge=500, le=64_000)
    max_turn_tokens: int = Field(600_000, ge=10_000, le=5_000_000)
    mcp_calls_per_minute: int = Field(60, ge=1, le=600)
    # Providers whose values the operator allows external models and MCP clients to receive.
    allowed_providers: list[str] = Field(default=[], max_length=200)


class NewToken(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    # local: a client whose model runs on this installation's own hardware.
    channel: Literal["external", "local"] = "external"
    # metadata: discovery and coverage only. data: values too. sql: values and read-only SQL.
    scope: Literal["metadata", "data", "sql"] = "sql"
    expires_days: int | None = Field(None, ge=1, le=3650)


class Store:
    def __init__(self, root=ROOT):
        self.path = Path(root) / FILE
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._open() as con:
            con.executescript(SCHEMA)
        self.path.chmod(0o600)

    @contextmanager
    def _open(self):
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        try:
            with con:
                yield con
        finally:
            con.close()

    # -- settings
    def settings(self):
        with self._open() as con:
            row = con.execute("SELECT value FROM settings").fetchone()
        return Settings.model_validate_json(row["value"]) if row else Settings()

    def save_settings(self, settings):
        with self._open() as con:
            con.execute(
                "INSERT OR REPLACE INTO settings VALUES (1, ?)",
                [settings.model_dump_json()],
            )

    # -- conversations
    def conversations(self):
        with self._open() as con:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM conversations ORDER BY updated_at DESC LIMIT 500"
                )
            ]

    def create(self, provider=None, model=None):
        row = dict(
            id=uuid.uuid4().hex,
            title="New conversation",
            created_at=utc_now(),
            updated_at=utc_now(),
            provider=provider,
            model=model,
        )
        with self._open() as con:
            con.execute(
                "INSERT INTO conversations VALUES (:id, :title, :created_at, :updated_at, :provider, :model)",
                row,
            )
        return row

    def conversation(self, key):
        with self._open() as con:
            row = con.execute(
                "SELECT * FROM conversations WHERE id = ?", [key]
            ).fetchone()
            if row is None:
                return None
            messages = con.execute(
                "SELECT id, role, created_at, content FROM messages WHERE conversation_id = ? ORDER BY id",
                [key],
            )
            return dict(
                row,
                messages=[
                    dict(
                        json.loads(m["content"]),
                        id=m["id"],
                        role=m["role"],
                        created_at=m["created_at"],
                    )
                    for m in messages
                ],
            )

    def rename(self, key, title):
        with self._open() as con:
            return con.execute(
                "UPDATE conversations SET title = ? WHERE id = ?", [title, key]
            ).rowcount

    def delete(self, key):
        with self._open() as con:
            return con.execute("DELETE FROM conversations WHERE id = ?", [key]).rowcount

    def append(self, key, role, content, provider=None, model=None):
        with self._open() as con:
            at = utc_now()
            added = con.execute(
                "INSERT INTO messages (conversation_id, role, created_at, content) VALUES (?, ?, ?, ?)",
                [key, role, at, json.dumps(content, ensure_ascii=False)],
            ).lastrowid
            con.execute(
                "UPDATE conversations SET updated_at = ?, provider = coalesce(?, provider), model = coalesce(?, model) WHERE id = ?",
                [at, provider, model, key],
            )
        return added

    def drop_answer(self, key):
        """Remove everything after the latest question, so it can be answered again."""
        with self._open() as con:
            con.execute(
                "DELETE FROM messages WHERE conversation_id = ?1 AND id > (SELECT max(id) FROM messages WHERE conversation_id = ?1 AND role = 'user')",
                [key],
            )

    def prune(self):
        days = self.settings().retention_days
        with self._open() as con:
            if days:
                cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
                    timespec="seconds"
                )
                con.execute("DELETE FROM conversations WHERE updated_at < ?", [cutoff])
            con.execute(
                "DELETE FROM audit WHERE id <= (SELECT max(id) FROM audit) - ?",
                [AUDIT_ROWS],
            )

    # -- MCP credentials
    def create_token(self, request):
        """The token is returned once. Only its hash is stored."""
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        expires = request.expires_days and (
            datetime.now(timezone.utc) + timedelta(days=request.expires_days)
        ).isoformat(timespec="seconds")
        row = dict(
            id=uuid.uuid4().hex[:12],
            name=request.name,
            hash=digest(token),
            channel=request.channel,
            scope=request.scope,
            created_at=utc_now(),
            expires_at=expires,
        )
        with self._open() as con:
            con.execute(
                "INSERT INTO tokens (id, name, hash, channel, scope, created_at, expires_at) VALUES (:id, :name, :hash, :channel, :scope, :created_at, :expires_at)",
                row,
            )
        return dict({k: v for k, v in row.items() if k != "hash"}, token=token)

    def tokens(self):
        with self._open() as con:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT id, name, channel, scope, created_at, expires_at, last_used_at, revoked_at FROM tokens ORDER BY created_at DESC"
                )
            ]

    def revoke(self, key):
        with self._open() as con:
            return con.execute(
                "UPDATE tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                [utc_now(), key],
            ).rowcount

    def authenticate(self, token):
        if not token or not token.startswith(TOKEN_PREFIX):
            return None
        with self._open() as con:
            row = con.execute(
                "SELECT * FROM tokens WHERE hash = ? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > ?)",
                [digest(token), utc_now()],
            ).fetchone()
            if row and (row["last_used_at"] or "")[:16] != utc_now()[:16]:
                con.execute(
                    "UPDATE tokens SET last_used_at = ? WHERE id = ?",
                    [utc_now(), row["id"]],
                )
        return dict(row) if row else None

    # -- audit
    def audit(self, client, tool, arguments, outcome):
        with self._open() as con:
            con.execute(
                "INSERT INTO audit (at, client, tool, arguments, ok, error, elapsed_ms, withheld) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    utc_now(),
                    client,
                    tool,
                    json.dumps(arguments, ensure_ascii=False, default=str)[:1000],
                    outcome.ok,
                    None if outcome.ok else outcome.content.get("error"),
                    outcome.elapsed_ms,
                    ",".join(outcome.withheld),
                ],
            )

    def audit_log(self, limit=100):
        with self._open() as con:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM audit ORDER BY id DESC LIMIT ?", [limit]
                )
            ]


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()
