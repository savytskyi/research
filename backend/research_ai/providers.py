"""Model providers behind one streaming interface. The official Anthropic SDK serves Claude and the official OpenAI SDK
serves OpenAI and every endpoint that speaks its chat protocol. Keys stay in this process."""

from dataclasses import dataclass, field
import ipaddress
import json
from urllib.parse import urlsplit

from backend.common.paths import ROOT


@dataclass(frozen=True)
class Kind:
    id: str
    name: str
    key: str | None
    base_url: str | None = None
    key_required: bool = True
    can_be_local: bool = False


KINDS = {
    k.id: k
    for k in (
        Kind("anthropic", "Anthropic", "ANTHROPIC_API_KEY"),
        Kind("openai", "OpenAI", "OPENAI_API_KEY", "https://api.openai.com/v1"),
        Kind(
            "gemini",
            "Google Gemini",
            "GEMINI_API_KEY",
            "https://generativelanguage.googleapis.com/v1beta/openai/",
        ),
        Kind(
            "openrouter",
            "OpenRouter",
            "OPENROUTER_API_KEY",
            "https://openrouter.ai/api/v1",
        ),
        Kind(
            "ollama",
            "Ollama",
            None,
            "http://127.0.0.1:11434/v1",
            key_required=False,
            can_be_local=True,
        ),
        Kind(
            "compatible",
            "OpenAI-compatible endpoint",
            "AI_COMPATIBLE_API_KEY",
            key_required=False,
            can_be_local=True,
        ),
    )
}
# USD per million tokens: input, output, cache read. Published first-party prices, checked 2026-12-10. Other models have
# no estimate unless the provider lists its price (OpenRouter).
CLAUDE_PRICES = {
    "claude-fable-5-2": (8, 40, 0.20),
    "claude-opus-5-6": (4, 20, 0.20),
    "claude-sonnet-5-6": (2, 10, 0.10),
}
NOT_CHAT = (
    "embed",
    "whisper",
    "tts",
    "dall-e",
    "image",
    "moderation",
    "audio",
    "realtime",
    "transcribe",
    "sora",
    "veo",
    "imagen",
    "aqa",
)


class ProviderError(Exception):
    """A message for the user. Never contains a credential."""


@dataclass
class Turn:
    text: str = ""
    tool_calls: list = field(default_factory=list)  # [{id, name, arguments}]
    stop: str = "end"  # end, tools, length, refusal
    usage: dict = field(default_factory=dict)
    native: object = None  # provider message, replayed unchanged to the same provider


def private_host(url):
    host = (urlsplit(url or "").hostname or "").lower()
    if host == "localhost" or host.endswith((".local", ".localhost")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback


def is_local(kind, settings, model):
    """Local inference: marked by the operator, on a private address, and not a model that Ollama runs in its cloud."""
    spec = KINDS[kind]
    return bool(
        spec.can_be_local
        and settings.local
        and private_host(settings.base_url or spec.base_url)
        and not str(model).endswith(("-cloud", ":cloud"))
    )


class Provider:
    def __init__(self, kind, settings, root=ROOT, http_client=None):
        from backend.common import app_settings

        self.kind, self.spec, self.settings = kind, KINDS[kind], settings
        self.base_url = settings.base_url or self.spec.base_url
        self.http_client = http_client
        self.key = (
            self.spec.key and app_settings.environment(root).get(self.spec.key) or None
        )

    @property
    def configured(self):
        return bool(
            self.settings.enabled
            and (self.key or not self.spec.key_required)
            and (self.base_url or self.kind == "anthropic")
        )

    def client(self):
        if not self.configured:
            raise ProviderError(
                f"{self.spec.name} is not configured. Add its API key or address under AI Research settings."
            )
        if self.kind == "anthropic":
            from anthropic import AsyncAnthropic

            return AsyncAnthropic(
                api_key=self.key,
                base_url=self.base_url,
                max_retries=2,
                timeout=600,
                http_client=self.http_client,
            )
        from openai import AsyncOpenAI

        # The SDK would otherwise read organization and key from this process's environment.
        return AsyncOpenAI(
            api_key=self.key or "none",
            base_url=self.base_url,
            organization="",
            project="",
            max_retries=2,
            timeout=600,
            http_client=self.http_client,
        )

    async def models(self):
        """Models the account can use, with tool support where the provider reports it."""
        found = []
        try:
            async with self.client() as client:
                if self.kind == "anthropic":
                    async for m in client.models.list():
                        found.append(
                            dict(
                                id=m.id,
                                name=m.display_name,
                                tools=True,
                                context=m.max_input_tokens,
                            )
                        )
                else:
                    async for m in client.models.list():
                        extra = m.model_extra or {}
                        name = m.id.removeprefix("models/")
                        if any(word in name.lower() for word in NOT_CHAT):
                            continue
                        supported = extra.get("supported_parameters")
                        found.append(
                            dict(
                                id=name,
                                name=extra.get("name") or name,
                                tools="tools" in supported if supported else None,
                                context=extra.get("context_length"),
                                prices=extra.get("pricing"),
                            )
                        )
        except ProviderError:
            raise
        except Exception as error:
            raise explain(error, self) from None
        known = {m["id"] for m in found}
        found += [
            dict(id=m, name=m, tools=None, context=None)
            for m in self.settings.models
            if m not in known
        ]
        return found

    async def stream(self, model, system, history, tools, max_tokens, on_text):
        """One model response. ``history`` is the neutral transcript of agent.py."""
        try:
            async with self.client() as client:
                run = self._anthropic if self.kind == "anthropic" else self._openai
                return await run(
                    client, model, system, history, tools, max_tokens, on_text
                )
        except ProviderError:
            raise
        except Exception as error:
            raise explain(error, self) from None

    async def _anthropic(
        self, client, model, system, history, tools, max_tokens, on_text
    ):
        messages = []
        for entry in history:
            if entry["role"] == "user":
                messages.append(dict(role="user", content=entry["text"]))
            elif entry["role"] == "tool":
                messages.append(
                    dict(
                        role="user",
                        content=[
                            dict(
                                type="tool_result",
                                tool_use_id=r["id"],
                                content=r["content"],
                                is_error=not r["ok"],
                            )
                            for r in entry["results"]
                        ],
                    )
                )
            else:
                content = entry.get("native") or [
                    *(
                        [dict(type="text", text=entry["text"])]
                        if entry["text"].strip()
                        else []
                    ),
                    *(
                        dict(
                            type="tool_use",
                            id=c["id"],
                            name=c["name"],
                            input=c["arguments"],
                        )
                        for c in entry["tool_calls"]
                    ),
                ]
                messages.append(
                    dict(
                        role="assistant",
                        content=content or [dict(type="text", text="(no answer)")],
                    )
                )
        definitions = [
            dict(name=t["name"], description=t["description"], input_schema=t["schema"])
            for t in tools
        ]
        async with client.messages.stream(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            cache_control={"type": "ephemeral"},
            **({"tools": definitions} if definitions else {}),
        ) as stream:
            async for text in stream.text_stream:
                await on_text(text)
            message = await stream.get_final_message()
        stop = {"tool_use": "tools", "max_tokens": "length", "refusal": "refusal"}.get(
            message.stop_reason, "end"
        )
        usage = message.usage
        cached, written = (
            usage.cache_read_input_tokens or 0,
            usage.cache_creation_input_tokens or 0,
        )
        return Turn(
            text="".join(b.text for b in message.content if b.type == "text"),
            tool_calls=[
                dict(id=b.id, name=b.name, arguments=b.input)
                for b in message.content
                if b.type == "tool_use"
            ]
            if stop == "tools"
            else [],
            stop=stop,
            usage=dict(
                input=usage.input_tokens + cached + written,
                output=usage.output_tokens,
                cached=cached,
                cache_written=written,
            ),
            native=[
                b.model_dump(mode="json", exclude_none=True) for b in message.content
            ]
            if stop == "tools" or stop == "end"
            else None,
        )

    async def _openai(self, client, model, system, history, tools, max_tokens, on_text):
        messages = [dict(role="system", content=system)]
        for entry in history:
            if entry["role"] == "user":
                messages.append(dict(role="user", content=entry["text"]))
            elif entry["role"] == "tool":
                messages += [
                    dict(role="tool", tool_call_id=r["id"], content=r["content"])
                    for r in entry["results"]
                ]
            else:
                messages.append(
                    entry.get("native")
                    or dict(
                        role="assistant",
                        content=entry["text"]
                        or ("" if entry["tool_calls"] else "(no answer)"),
                        **(
                            {
                                "tool_calls": [
                                    dict(
                                        id=c["id"],
                                        type="function",
                                        function=dict(
                                            name=c["name"],
                                            arguments=json.dumps(c["arguments"]),
                                        ),
                                    )
                                    for c in entry["tool_calls"]
                                ]
                            }
                            if entry["tool_calls"]
                            else {}
                        ),
                    )
                )
        definitions = [
            dict(
                type="function",
                function=dict(
                    name=t["name"], description=t["description"], parameters=t["schema"]
                ),
            )
            for t in tools
        ]
        limit = "max_completion_tokens" if self.kind == "openai" else "max_tokens"
        text, calls, finish, usage = [], {}, None, None
        stream = await client.chat.completions.create(
            model=model,
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
            **{limit: max_tokens},
            **({"tools": definitions} if definitions else {}),
        )
        async with stream:
            async for chunk in stream:
                usage = chunk.usage or usage
                for choice in chunk.choices:
                    finish = choice.finish_reason or finish
                    if choice.delta and choice.delta.content:
                        text.append(choice.delta.content)
                        await on_text(choice.delta.content)
                    for part in (choice.delta and choice.delta.tool_calls) or []:
                        key = part.index if part.index is not None else len(calls)
                        call = calls.setdefault(
                            key,
                            dict(
                                id="",
                                type="function",
                                function=dict(name="", arguments=""),
                            ),
                        )
                        call["id"] = part.id or call["id"]
                        call.update(
                            part.model_extra or {}
                        )  # Gemini needs its signature back
                        if part.function:
                            call["function"]["name"] += part.function.name or ""
                            call["function"]["arguments"] += (
                                part.function.arguments or ""
                            )
        body = "".join(text)
        ordered = [calls[key] for key in sorted(calls)]
        for number, call in enumerate(ordered):
            call["id"] = call["id"] or f"call_{number}"
        parsed, broken = [], finish == "length"
        for call in ordered:
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except ValueError:
                arguments = None
            if not isinstance(arguments, dict):
                # Sent back as an invalid call, so the model can correct it.
                call["function"]["arguments"], arguments = (
                    "{}",
                    dict(_invalid="The arguments were not a JSON object"),
                )
            parsed.append(
                dict(id=call["id"], name=call["function"]["name"], arguments=arguments)
            )
        tooling = bool(parsed) and not broken
        counts = (
            dict(
                input=usage.prompt_tokens,
                output=usage.completion_tokens,
                cached=(
                    usage.prompt_tokens_details
                    and usage.prompt_tokens_details.cached_tokens
                )
                or 0,
            )
            if usage
            else {}
        )
        return Turn(
            text=body,
            tool_calls=parsed if tooling else [],
            stop="tools"
            if tooling
            else {"length": "length", "content_filter": "refusal"}.get(finish, "end"),
            usage=counts,
            native=dict(role="assistant", content=body or None, tool_calls=ordered)
            if tooling
            else None,
        )

    def cost(self, model, usage, prices=None):
        """Estimated USD, or None when there is no reliable price."""
        if not usage:
            return None
        cached, written = usage.get("cached", 0), usage.get("cache_written", 0)
        if self.kind == "anthropic" and model in CLAUDE_PRICES:
            into, out, read = CLAUDE_PRICES[model]
            fresh = usage["input"] - cached - written
            return (
                fresh * into
                + written * into * 1.25
                + cached * read
                + usage["output"] * out
            ) / 1e6
        if prices and prices.get("prompt") and prices.get("completion"):
            return usage["input"] * float(prices["prompt"]) + usage["output"] * float(
                prices["completion"]
            )
        return None


def explain(error, provider):
    """Turn SDK errors into advice, without request details that could hold a key."""
    status = getattr(error, "status_code", None)
    name = provider.spec.name
    body = getattr(error, "body", None)
    detail = body.get("error", body) if isinstance(body, dict) else None
    detail = detail.get("message") if isinstance(detail, dict) else None
    detail = str(detail or "")[:300]
    if provider.key:
        detail = detail.replace(provider.key, "***")
    if status in (401, 403):
        # Some providers echo part of the rejected key.
        return ProviderError(
            f"{name} rejected the API key or its permissions ({status})."
        )
    advice = {
        404: "The model or address was not found. Check the model ID.",
        413: "The conversation is too large for this model. Start a new one or ask for less data.",
        429: "The rate limit or spending limit was reached. Wait or check the account.",
    }.get(status)
    if status:
        return ProviderError(
            " ".join(filter(None, [f"{name} answered {status}.", advice, detail]))
        )
    if "Connection" in type(error).__name__ or "Timeout" in type(error).__name__:
        return ProviderError(
            f"{name} is not reachable at {urlsplit(provider.base_url or 'https://api.anthropic.com').netloc}."
        )
    return ProviderError(f"{name} failed ({type(error).__name__}).")
