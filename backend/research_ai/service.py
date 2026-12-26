"""The AI Research process: chat, settings and MCP on a private Unix socket. The web server starts it on first use and
is its only client (frontend/server/ai). It exits when idle, so an unused feature costs no memory."""

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
import time

from mcp.server.streamable_http_manager import (
    StreamableHTTPASGIApp,
    StreamableHTTPSessionManager,
)
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Mount, Route

from backend.research_ai import policy
from backend.research_ai.agent import Agent, question_text
from backend.research_ai.catalog import Catalog
from backend.research_ai.mcp_server import build
from backend.research_ai.providers import (
    KINDS,
    Provider,
    ProviderError,
    is_local,
    private_host,
)
from backend.research_ai.runner import Core, Worker
from backend.research_ai.store import NewToken, ProviderSettings, Settings, Store
from backend.research_ai.toolbox import Toolbox

log = logging.getLogger("research_ai")
IDLE_SECONDS = 900
MAX_ANSWERS = 3
MAX_QUESTION = 20_000


def check_settings(settings):
    """Rules that need the provider and disclosure registries. Raises ValueError."""
    if unknown := set(settings.providers) - set(KINDS):
        raise ValueError(f"Unknown provider {', '.join(sorted(unknown))}")
    if unknown := set(settings.allowed_providers) - set(policy.providers()):
        raise ValueError(f"Unknown data provider {', '.join(sorted(unknown))}")
    for kind, choice in settings.providers.items():
        address = choice.base_url
        if address and not address.startswith(("https://", "http://")):
            raise ValueError("A provider address must start with https:// or http://")
        if address and address.startswith("http://") and not private_host(address):
            raise ValueError(
                "A public provider address must use https://, because the API key is sent to it",
            )
        if choice.local and not (
            KINDS[kind].can_be_local and private_host(address or KINDS[kind].base_url)
        ):
            raise ValueError(
                "Only a model server on this computer or a private network address can be marked local",
            )


class Service:
    def __init__(self, store=None, core=None, worker=None, provider_class=Provider):
        self.store = store or Store()
        self.core = core or Core()
        self.toolbox = Toolbox(Catalog(self.core, worker or Worker()))
        self.provider_class = provider_class
        self.agent = Agent(self.store, self.toolbox, provider_class)
        self.answering, self.busy, self.last_used = set(), 0, time.monotonic()
        self.prices = {}
        self.mcp = StreamableHTTPSessionManager(
            build(self.store, self.toolbox, self.credential),
            json_response=True,
            stateless=True,
            max_request_body_size=256 * 1024,
            json_cancel_on_disconnect=True,
        )

    # -- MCP
    def credential(self, ctx):
        scheme, _, token = ctx.request.headers.get("authorization", "").partition(" ")
        return (
            self.store.authenticate(token.strip())
            if scheme.lower() == "bearer"
            else None
        )

    async def mcp_app(self, scope, receive, send):
        if scope["type"] != "http":
            return
        self.last_used = time.monotonic()
        headers = dict(scope["headers"])
        scheme, _, token = (
            headers.get(b"authorization", b"").decode("latin-1").partition(" ")
        )
        if not self.store.settings().mcp_enabled:
            return await JSONResponse(dict(error="The MCP server is disabled"), 404)(
                scope, receive, send
            )
        if scheme.lower() != "bearer" or not self.store.authenticate(token.strip()):
            return await JSONResponse(
                dict(error="A valid access token is required"),
                401,
                {"WWW-Authenticate": 'Bearer realm="savytskyi-research"'},
            )(scope, receive, send)
        self.busy += 1
        try:
            await StreamableHTTPASGIApp(self.mcp)(scope, receive, send)
        finally:
            self.busy -= 1
            self.last_used = time.monotonic()

    # -- settings and providers
    def provider(self, kind, settings=None):
        if kind not in KINDS:
            raise HTTPException(404, "Unknown provider")
        settings = settings or self.store.settings()
        return self.provider_class(
            kind,
            settings.providers.get(kind) or ProviderSettings(),
        )

    async def status(self, request):
        """What the chat page needs. Never contains a credential."""
        settings = self.store.settings()
        rows = []
        for kind, spec in KINDS.items():
            provider = self.provider(kind, settings)
            choice = provider.settings
            rows.append(
                dict(
                    id=kind,
                    name=spec.name,
                    configured=provider.configured,
                    enabled=choice.enabled,
                    key_setting=spec.key,
                    has_key=bool(provider.key),
                    key_required=spec.key_required,
                    base_url=choice.base_url,
                    default_base_url=spec.base_url,
                    models=choice.models,
                    can_be_local=spec.can_be_local,
                    local=is_local(kind, choice, ""),
                    private_address=private_host(provider.base_url),
                )
            )
        return dict(
            chat_enabled=settings.chat_enabled,
            mcp_enabled=settings.mcp_enabled,
            providers=rows,
            default_provider=settings.default_provider,
            default_model=settings.default_model,
        )

    async def read_settings(self, request):
        known = policy.providers()
        disclosure = [
            dict(
                id=i,
                name=row["name"],
                classification=row["classification"],
                note=row.get("license_note"),
                terms=row.get("terms"),
            )
            for i, row in known.items()
            if row["classification"] != "NOT_APPLICABLE"
        ]
        return dict(
            settings=self.store.settings().model_dump(),
            disclosure=disclosure,
            status=await self.status(request),
        )

    async def write_settings(self, request):
        settings = Settings.model_validate(await body(request))
        try:
            check_settings(settings)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        self.store.save_settings(settings)
        self.store.prune()
        return await self.read_settings(request)

    async def models(self, request):
        kind = request.path_params["kind"]
        found = await self.provider(kind).models()
        self.prices.update({(kind, m["id"]): m.pop("prices", None) for m in found})
        return dict(models=found)

    async def test(self, request):
        """Connection test: list models, then ask the chosen model for one tool call."""
        provider, wanted = (
            self.provider(request.path_params["kind"]),
            (await body(request)).get("model"),
        )
        result = dict(connected=True, models=len(await provider.models()))
        if wanted:
            probe = dict(
                name="report_status",
                description="Report the status word given by the user.",
                schema=dict(
                    type="object",
                    properties=dict(status=dict(type="string")),
                    required=["status"],
                ),
            )

            async def ignore(_):
                pass

            turn = await provider.stream(
                wanted,
                "Call the tool the user asks for.",
                [dict(role="user", text="Call report_status with status 'ready'.")],
                [probe],
                2_000,
                ignore,
            )
            result.update(
                model=wanted,
                answered=True,
                tool_calling=bool(
                    turn.tool_calls and turn.tool_calls[0]["name"] == "report_status"
                ),
                usage=turn.usage,
            )
        return result

    # -- conversations
    async def conversations(self, request):
        if request.method == "POST":
            return self.store.create()
        return dict(conversations=self.store.conversations())

    def found(self, request):
        row = self.store.conversation(request.path_params["id"])
        if row is None:
            raise HTTPException(404, "Conversation not found")
        return row

    async def conversation(self, request):
        row = self.found(request)
        if request.method == "DELETE":
            if row["id"] in self.answering:
                raise HTTPException(409, "Stop the answer first")
            self.store.delete(row["id"])
            return dict(ok=True)
        if request.method == "PATCH":
            title = str((await body(request)).get("title") or "").strip()[:200]
            if not title:
                raise HTTPException(400, "A title is required")
            self.store.rename(row["id"], title)
            return dict(ok=True, title=title)
        for m in row["messages"]:
            for private in ("native", "mark", "sent", "access"):
                m.pop(private, None)
            for r in m.get("results", []):
                r.pop("content", None)
        return dict(row, answering=row["id"] in self.answering)

    async def message(self, request):
        """Ask or retry. Streams server-sent events until the answer is complete. Closing the request stops it."""
        row, data = self.found(request), await body(request)
        settings = self.store.settings()
        if not settings.chat_enabled:
            raise HTTPException(403, "AI Chat is disabled")
        kind, model = (
            data.get("provider") or settings.default_provider,
            data.get("model") or settings.default_model,
        )
        if not kind or not model:
            raise HTTPException(400, "Choose a provider and model")
        if not self.provider(kind, settings).configured:
            raise HTTPException(400, f"{KINDS[kind].name} is not configured")
        if row["id"] in self.answering:
            raise HTTPException(409, "This conversation is already being answered")
        if len(self.answering) >= MAX_ANSWERS:
            raise HTTPException(429, "Too many answers are in progress")
        if data.get("retry"):
            if not any(m["role"] == "user" for m in row["messages"]):
                raise HTTPException(400, "There is no question to retry")
            self.store.drop_answer(row["id"])
        else:
            text = str(data.get("text") or "").strip()
            if not text or len(text) > MAX_QUESTION:
                raise HTTPException(
                    400, f"A question of up to {MAX_QUESTION} characters is required"
                )
            self.store.append(
                row["id"],
                "user",
                dict(text=text, sent=question_text(text)),
                kind,
                str(model),
            )
            if not row["messages"]:
                self.store.rename(row["id"], " ".join(text.split())[:80])
        return StreamingResponse(
            self.events(row["id"], kind, str(model)[:200]),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    def events(self, key, kind, model):
        """Start the answer and return its event stream. The conversation is taken at once, so a second question that
        arrives before the stream is read is refused."""
        queue = asyncio.Queue()

        async def emit(name, data):
            await queue.put((name, data))

        async def answer():
            try:
                await self.agent.run(
                    key, kind, model, emit, self.prices.get((kind, model))
                )
            except ProviderError as error:
                await emit("error", dict(message=str(error)))
            except Exception as error:
                log.exception("answer failed")
                await emit(
                    "error",
                    dict(
                        message=f"The answer failed ({type(error).__name__}). The problem was logged."
                    ),
                )
            finally:
                await queue.put(None)

        self.answering.add(key)
        task = asyncio.create_task(answer())

        # Not in the cleanup below: a dropped connection cancels that at its first await.
        def release(_):
            self.answering.discard(key)
            self.last_used = time.monotonic()

        task.add_done_callback(release)

        async def stream():
            try:
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), 15)
                    except TimeoutError:
                        yield ": waiting\n\n"
                        continue
                    if item is None:
                        break
                    yield f"event: {item[0]}\ndata: {json.dumps(item[1], ensure_ascii=False, default=str)}\n\n"
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        return stream()

    # -- MCP administration
    async def tokens(self, request):
        if request.method == "POST":
            return self.store.create_token(NewToken.model_validate(await body(request)))
        return dict(tokens=self.store.tokens())

    async def revoke(self, request):
        if not self.store.revoke(request.path_params["id"]):
            raise HTTPException(404, "Token not found")
        return dict(ok=True)

    async def audit(self, request):
        return dict(entries=self.store.audit_log(200))

    async def tools(self, request):
        return dict(
            tools=[
                dict(name=t.name, description=t.description, values=t.values)
                for t in (await self.toolbox.tools()).values()
            ]
        )

    # -- process
    def app(self, on_idle=None):
        def json_route(path, handler, methods):
            async def endpoint(request):
                self.last_used = time.monotonic()
                try:
                    found = await handler(request)
                except ValidationError as error:
                    first = error.errors()[0]
                    raise HTTPException(
                        400, f"{'.'.join(map(str, first['loc']))}: {first['msg']}"
                    ) from None
                except ProviderError as error:
                    raise HTTPException(502, str(error)) from None
                return (
                    found
                    if isinstance(found, StreamingResponse)
                    else JSONResponse(found)
                )

            return Route(path, endpoint, methods=methods)

        async def failed(request, error):
            return JSONResponse(dict(error=error.detail), error.status_code)

        async def watch():
            while True:
                await asyncio.sleep(30)
                if (
                    not self.busy
                    and not self.answering
                    and time.monotonic() - self.last_used > IDLE_SECONDS
                ):
                    return on_idle()

        @asynccontextmanager
        async def lifespan(app):
            self.store.prune()
            async with self.mcp.run():
                watcher = asyncio.create_task(watch()) if on_idle else None
                yield
                if watcher:
                    watcher.cancel()
            await self.core.close()

        return Starlette(
            routes=[
                json_route("/status", self.status, ["GET"]),
                json_route("/settings", self.read_settings, ["GET"]),
                json_route("/settings", self.write_settings, ["PUT"]),
                json_route("/providers/{kind}/models", self.models, ["GET"]),
                json_route("/providers/{kind}/test", self.test, ["POST"]),
                json_route("/conversations", self.conversations, ["GET", "POST"]),
                json_route(
                    "/conversations/{id}", self.conversation, ["GET", "PATCH", "DELETE"]
                ),
                json_route("/conversations/{id}/messages", self.message, ["POST"]),
                json_route("/tokens", self.tokens, ["GET", "POST"]),
                json_route("/tokens/{id}", self.revoke, ["DELETE"]),
                json_route("/audit", self.audit, ["GET"]),
                json_route("/tools", self.tools, ["GET"]),
                Mount("/mcp", app=self.mcp_app),
            ],
            exception_handlers={HTTPException: failed},
            lifespan=lifespan,
        )


async def body(request):
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "A JSON object is required")
    return data


def serve(socket_path):
    import uvicorn

    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(name)s %(message)s"
    )
    os.umask(0o077)
    service, server = Service(), None

    def stop():
        server.should_exit = True

    server = uvicorn.Server(
        uvicorn.Config(
            service.app(stop),
            uds=socket_path,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=5,
            lifespan="on",
        )
    )
    server.run()
