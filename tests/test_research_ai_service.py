"""AI Research with real files and protocols: the DuckDB sandbox, SQLite state, the HTTP service and an MCP client."""

import asyncio
from contextlib import asynccontextmanager
import json
import tempfile

import duckdb
import httpx2
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
import pytest
import uvicorn

from backend.research_ai import policy
from backend.research_ai.providers import Provider, Turn
from backend.research_ai.reads.tables import fetch, sandbox
from backend.research_ai.service import Service
from backend.research_ai.store import NewToken, Settings, Store
from tests.test_research_ai import FakeCore, FakeWorker


@pytest.fixture
def attached(tmp_path):
    with duckdb.connect(str(tmp_path / "db.duckdb")) as con:
        con.execute("CREATE TABLE stocks AS SELECT range AS a FROM range(1000)")
    (tmp_path / "secret.csv").write_text("key\nhunter2\n")
    con = duckdb.connect(":memory:")
    con.execute(f"ATTACH '{tmp_path / 'db.duckdb'}' AS energy (READ_ONLY)")
    sandbox(con, 128)
    yield con, tmp_path
    con.close()


def test_the_engine_refuses_files_and_writes_without_the_validator(attached):
    con, folder = attached
    for query in (
        f"SELECT * FROM read_csv('{folder}/secret.csv')",
        f"SELECT * FROM '{folder}/secret.csv'",
        f"ATTACH '{folder}/other.duckdb'",
        f"COPY (SELECT 1) TO '{folder}/out.csv'",
        "INSERT INTO energy.stocks VALUES (1)",
        "WITH x AS (DELETE FROM energy.stocks RETURNING a) SELECT * FROM x",
        "SET enable_external_access = true",
        "SET memory_limit = '8GB'",
        "INSTALL httpfs",
    ):
        with pytest.raises(duckdb.Error):
            con.execute(query).fetchall()
    assert con.execute("SELECT count(*) FROM energy.stocks").fetchone() == (1000,)


def test_results_are_bounded_by_rows_and_bytes(attached):
    con, _ = attached
    found = fetch(con, "SELECT * FROM energy.stocks", None, 10, 10_000)
    assert len(found["rows"]) == 10 and found["truncated"]
    found = fetch(con, "SELECT repeat('x', 1000) FROM energy.stocks", None, 1000, 5_000)
    assert len(found["rows"]) == 4 and "size limit" in found["truncated"]


def test_tokens_are_hashed_scoped_and_revocable(tmp_path):
    store = Store(tmp_path)
    made = store.create_token(NewToken(name="laptop", scope="data"))
    assert made["token"].encode() not in store.path.read_bytes()
    assert store.path.stat().st_mode & 0o777 == 0o600
    assert store.authenticate(made["token"])["scope"] == "data"
    assert "hash" not in store.tokens()[0] and store.tokens()[0]["last_used_at"]
    assert (
        store.authenticate(made["token"] + "x") is None
        and store.authenticate("") is None
    )
    store.revoke(made["id"])
    assert store.authenticate(made["token"]) is None
    expired = store.create_token(NewToken(name="old", expires_days=1))
    with store._open() as con:
        con.execute(
            "UPDATE tokens SET expires_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
            [expired["id"]],
        )
    assert store.authenticate(expired["token"]) is None


def test_conversations_retry_and_retention(tmp_path):
    store = Store(tmp_path)
    key = store.create()["id"]
    store.append(key, "user", dict(text="one"))
    store.append(key, "assistant", dict(text="first"))
    store.append(key, "user", dict(text="two"))
    store.append(key, "tool", dict(results=[]))
    store.append(key, "assistant", dict(text="second"))
    store.drop_answer(key)
    assert [m["text"] for m in store.conversation(key)["messages"]] == [
        "one",
        "first",
        "two",
    ]
    with store._open() as con:
        con.execute("UPDATE conversations SET updated_at = '2020-01-01T00:00:00+00:00'")
    store.save_settings(Settings(retention_days=0))
    store.prune()
    assert store.conversations()
    store.save_settings(Settings(retention_days=30))
    store.prune()
    assert not store.conversations()


# -- service
class Echo:
    """Asks for one restricted series, then answers."""

    spec, key, base_url, configured = None, "sk-hidden", None, True

    def __init__(self, kind, settings):
        self.settings = settings

    async def models(self):
        return [dict(id="m", name="M", tools=True, context=1000)]

    async def stream(self, model, system, history, tools, max_tokens, on_text):
        if history[-1]["role"] == "user" and "wait" in history[-1]["text"]:
            await on_text("Working")
            await asyncio.sleep(30)
        if history[-1]["role"] == "user" and len(tools) > 1:
            return Turn(
                "",
                [
                    dict(
                        id="t1",
                        name="query_timeseries",
                        arguments=dict(id="energy:b", limit=1),
                    )
                ],
                "tools",
                dict(input=1, output=1),
                native=["reasoning"],
            )
        await on_text("Answer")
        return Turn("Answer", stop="end", usage=dict(input=1, output=1))

    def cost(self, model, usage, prices=None):
        return 0.5


@asynccontextmanager
async def running(tmp_path, provider_class=Echo, core=None):
    service = Service(Store(tmp_path), core or FakeCore(), FakeWorker(), provider_class)
    app = service.app()
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as http:
            yield service, http


def events(text):
    blocks = [b.split("\n") for b in text.split("\n\n") if b.startswith("event: ")]
    return [(b[0][7:], json.loads(b[1][6:])) for b in blocks]


def test_chat_over_http(tmp_path):
    async def run():
        async with running(tmp_path) as (service, http):
            key = (await http.post("/conversations")).json()["id"]
            assert (
                await http.post(f"/conversations/{key}/messages", json=dict(text="hi"))
            ).status_code == 400
            answer = await http.post(
                f"/conversations/{key}/messages",
                json=dict(text="How much crude?", provider="anthropic", model="m"),
            )
            found = events(answer.text)
            assert [n for n, _ in found] == [
                "thinking",
                "tool_start",
                "tool_result",
                "thinking",
                "text",
                "done",
            ]
            assert found[2][1]["withheld"] == ["ibkr"]
            assert found[-1][1]["usage"]["cost_usd"] == 1.0
            row = (await http.get(f"/conversations/{key}")).json()
            assert row["title"] == "How much crude?" and [
                m["role"] for m in row["messages"]
            ] == ["user", "assistant", "tool", "assistant"]
            assert "reasoning" not in json.dumps(row) and "sk-hidden" not in json.dumps(
                row
            )
            again = await http.post(
                f"/conversations/{key}/messages",
                json=dict(retry=True, provider="anthropic", model="m"),
            )
            assert events(again.text)[-1][0] == "done"
            assert (
                len((await http.get(f"/conversations/{key}")).json()["messages"]) == 4
            )
            assert (
                await http.patch(f"/conversations/{key}", json=dict(title="Crude"))
            ).json()["title"] == "Crude"
            assert (await http.delete(f"/conversations/{key}")).status_code == 200
            assert (await http.get(f"/conversations/{key}")).status_code == 404

    asyncio.run(run())


def test_closing_the_stream_stops_the_answer(tmp_path):
    async def run():
        async with running(tmp_path) as (service, http):
            key = service.store.create()["id"]
            service.store.append(key, "user", dict(text="wait"))
            stream = service.events(key, "anthropic", "m")
            await anext(stream)
            assert "Working" in await anext(stream)
            assert key in service.answering
            await stream.aclose()
            assert not service.answering
            last = service.store.conversation(key)["messages"][-1]
            assert last["stopped"] and last["text"] == "Working"

    asyncio.run(run())


def test_simultaneous_questions_get_one_answer(tmp_path):
    async def run():
        async with running(tmp_path) as (service, http):
            key = service.store.create()["id"]
            answers = await asyncio.gather(
                *(
                    http.post(
                        f"/conversations/{key}/messages",
                        json=dict(text="hi", provider="anthropic", model="m"),
                    )
                    for _ in range(5)
                )
            )
            assert sorted(a.status_code for a in answers) == [200, 409, 409, 409, 409]
            assert not service.answering

    asyncio.run(run())


def test_a_dropped_connection_frees_the_conversation(tmp_path):
    """Over a real socket, the web framework cancels the stream repeatedly while it cleans up."""

    async def run():
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            path = f"{folder}/s"
            service = Service(Store(tmp_path), FakeCore(), FakeWorker(), Echo)
            server = uvicorn.Server(
                uvicorn.Config(service.app(), uds=path, log_level="error")
            )
            serving = asyncio.create_task(server.serve())
            while not server.started:
                await asyncio.sleep(0.01)
            key = service.store.create()["id"]
            async with httpx2.AsyncClient(
                transport=httpx2.AsyncHTTPTransport(uds=path), base_url="http://ai"
            ) as http:
                async with http.stream(
                    "POST",
                    f"/conversations/{key}/messages",
                    json=dict(text="wait", provider="anthropic", model="m"),
                ) as answer:
                    async for chunk in answer.aiter_text():
                        if "Working" in chunk:
                            break
                    assert key in service.answering
                async with asyncio.timeout(5):
                    while service.answering:
                        await asyncio.sleep(0.01)
                assert (await http.delete(f"/conversations/{key}")).status_code == 200
            server.should_exit = True
            await serving

    asyncio.run(run())


def test_settings_are_validated(tmp_path):
    async def run():
        async with running(tmp_path) as (service, http):
            base = Settings().model_dump()
            for change, message in (
                (dict(providers=dict(nope={})), "Unknown provider"),
                (dict(allowed_providers=["nope"]), "Unknown data provider"),
                (
                    dict(
                        providers=dict(
                            compatible=dict(base_url="http://api.example.com/v1")
                        )
                    ),
                    "https",
                ),
                (
                    dict(
                        providers=dict(
                            compatible=dict(
                                base_url="https://api.example.com/v1", local=True
                            )
                        )
                    ),
                    "private network",
                ),
                (dict(max_tool_calls=1000), "max_tool_calls"),
            ):
                answer = await http.put("/settings", json=base | change)
                assert answer.status_code == 400 and message in answer.json()["error"]

    asyncio.run(run())


def test_status_works_without_any_provider(tmp_path, monkeypatch):
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "backend.common.app_settings.environment",
        lambda root: {"OPENAI_API_KEY": "sk-hidden"},
    )

    async def run():
        async with running(tmp_path, Provider) as (service, http):
            answer = await http.get("/status")
            assert "sk-hidden" not in answer.text
            # A key found in the environment does not switch its provider on.
            state = {p["id"]: p for p in answer.json()["providers"]}
            assert state["openai"]["has_key"]
            assert not any(p["configured"] for p in state.values())
            await http.put(
                "/settings",
                json=Settings(
                    chat_enabled=False,
                    providers=dict(openai=dict(enabled=True)),
                    default_provider="openai",
                    default_model="m",
                ).model_dump(),
            )
            key = (await http.post("/conversations")).json()["id"]
            assert (
                await http.post(f"/conversations/{key}/messages", json=dict(text="hi"))
            ).status_code == 403

    asyncio.run(run())


# -- MCP
def test_an_mcp_client_discovers_and_calls_tools(tmp_path):
    async def run():
        async with running(tmp_path) as (service, http):
            app = http._transport.app
            made = service.store.create_token(NewToken(name="client", scope="data"))

            def client(token):
                return httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    base_url="http://127.0.0.1",
                    headers=dict(Authorization=f"Bearer {token}"),
                )

            assert (
                await http.post("/mcp/", json={})
            ).status_code == 404  # disabled by default
            service.store.save_settings(
                Settings(mcp_enabled=True, mcp_calls_per_minute=6)
            )
            assert (await http.post("/mcp/", json={})).status_code == 401
            assert (
                await http.post(
                    "/mcp/", json={}, headers=dict(Authorization="Bearer sr_mcp_wrong")
                )
            ).status_code == 401
            async with client(made["token"]) as authorized:
                async with Client(
                    streamable_http_client(
                        "http://127.0.0.1/mcp/", http_client=authorized
                    )
                ) as mcp:
                    names = [t.name for t in (await mcp.list_tools()).tools]
                    assert (
                        "query_timeseries" in names
                        and "execute_readonly_sql" not in names
                    )
                    assert "plugin_incidents_incidents" in names
                    tool = next(
                        t
                        for t in (await mcp.list_tools()).tools
                        if t.name == "query_timeseries"
                    )
                    assert tool.annotations.read_only_hint
                    found = await mcp.call_tool(
                        "query_timeseries", dict(id="energy:a", limit=1)
                    )
                    assert found.structured_content["observations"] == [
                        ["2026-01-28", 28.0]
                    ]
                    assert json.loads(found.content[0].text) == found.structured_content
                    hidden = await mcp.call_tool(
                        "query_timeseries", dict(id="energy:b", limit=1)
                    )
                    assert (
                        "28.0" not in hidden.content[0].text
                        and "withheld" in hidden.content[0].text
                    )
                    sql = await mcp.call_tool(
                        "execute_readonly_sql", dict(query="select 1")
                    )
                    assert sql.is_error and sql.structured_content["error"] == "denied"
                    assert (
                        await mcp.call_tool("query_timeseries", dict(id="x"))
                    ).is_error
                    assert (await mcp.list_resources()).resources[
                        0
                    ].uri == "research://catalog"
                    assert (
                        "us-petroleum-inventories"
                        in (await mcp.read_resource("research://catalog"))
                        .contents[0]
                        .text
                    )
                    for _ in range(3):
                        last = await mcp.call_tool(
                            "query_timeseries", dict(id="energy:a")
                        )
                    assert last.structured_content["error"] == "rate_limited"
                    service.store.revoke(made["id"])
                    with pytest.raises(Exception):
                        await mcp.call_tool("query_timeseries", dict(id="energy:a"))
            assert {row["client"] for row in service.store.audit_log()} == {
                "mcp:client"
            }

    asyncio.run(run())


def test_local_channel_is_an_explicit_choice(tmp_path):
    assert NewToken(name="x").channel == policy.EXTERNAL


def test_settings_from_the_command_line(tmp_path, monkeypatch, capsys):
    from backend.research_ai import __main__ as cli, store

    path = tmp_path / "ai.sqlite"
    monkeypatch.setattr(store, "Store", lambda: Store(path))
    cli.main(["set", "mcp_enabled", "true"])
    assert Store(path).settings().mcp_enabled
    for name, value in (
        ("mcp_enable", "true"),
        ("max_tool_calls", "0"),
        ("providers", '{"openai": {"base_url": "http://example.com/v1"}}'),
    ):
        with pytest.raises(SystemExit) as refused:
            cli.main(["set", name, value])
        assert refused.value.code not in (0, None)
    assert "sk-" not in capsys.readouterr().out


def test_a_growing_day_of_books_reads_only_its_new_files(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from backend.research_ai.reads import books

    day, start = "2026-12-20", books._day_ms("2026-12-20")
    files, scanned = [], []

    def add(name, *rows):
        path = str(tmp_path / f"{name}.parquet")
        values = ", ".join(f"('{i}', {start + m * 60_000})" for i, m in rows)
        duckdb.sql(
            f"COPY (SELECT * FROM (VALUES {values}) t(instrument, time_ms)) TO '{path}'"
        )
        files.append(path)

    def scan(con, chosen, *rest, original=books._scan):
        scanned.append(len(chosen))
        return original(con, chosen, *rest)

    monkeypatch.setattr(books, "ROOT", tmp_path)
    monkeypatch.setattr(books, "_scan", scan)
    monkeypatch.setattr(
        books,
        "storage",
        lambda: SimpleNamespace(settings=SimpleNamespace(readonly=False)),
    )
    store = SimpleNamespace(files=lambda *a: sorted(files))

    def index():
        with books._connection() as con:
            return books._index_day(con, store, "x", day)

    add("a", ("BTC", 0), ("BTC", 1), ("BTC", 5))
    assert index()["BTC"][2] == [[0, 2], [5, 6]]
    add("b", ("BTC", 2), ("ETH", 7))
    grown = index()
    assert grown["BTC"] == [start, start + 300_000, [[0, 3], [5, 6]]]
    assert grown["ETH"][2] == [[7, 8]]
    assert index() == grown and scanned == [1, 1]
    # Compaction replaces the batches, so the day is read again.
    files.clear()
    add("day", ("BTC", 0), ("BTC", 1), ("BTC", 2), ("BTC", 5), ("ETH", 7))
    assert index() == grown and scanned == [1, 1, 1]
