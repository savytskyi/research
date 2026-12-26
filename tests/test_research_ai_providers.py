"""Provider streaming against recorded protocol shapes. No request leaves the process."""

import asyncio
import json

import httpx2
import pytest

from backend.research_ai.providers import Provider, ProviderError
from backend.research_ai.store import ProviderSettings

TOOLS = [
    dict(
        name="get_inventories",
        description="Inventories",
        schema=dict(type="object", properties=dict(product=dict(type="string"))),
    )
]
HISTORY = [
    dict(role="user", text="How are stocks?"),
    dict(
        role="assistant",
        text="Looking.",
        tool_calls=[dict(id="c0", name="get_inventories", arguments={})],
    ),
    dict(role="tool", results=[dict(id="c0", ok=False, content="unavailable")]),
]


def sse(events, named):
    return "".join(
        (f"event: {e['type']}\n" if named else "")
        + f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n"
        for e in events
    )


def provider(kind, reply, seen):
    def handle(request):
        seen.append((request, json.loads(request.content or b"null")))
        status, body = reply
        kind_of_body = "text/event-stream" if status == 200 else "application/json"
        return httpx2.Response(
            status, headers={"Content-Type": kind_of_body}, text=body
        )

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handle))
    subject = Provider(
        kind,
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:9/v1")
        if kind == "compatible"
        else ProviderSettings(enabled=True),
        http_client=client,
    )
    subject.key = "sk-test-secret"
    return subject


def answer(subject, history=HISTORY):
    said = []

    async def on_text(text):
        said.append(text)

    async def run():
        return await subject.stream("model-x", "Rules", history, TOOLS, 900, on_text)

    return asyncio.run(run()), said


def anthropic_stream(stop, blocks):
    events = [
        dict(
            type="message_start",
            message=dict(
                id="m1",
                type="message",
                role="assistant",
                model="model-x",
                content=[],
                stop_reason=None,
                stop_sequence=None,
                usage=dict(
                    input_tokens=10,
                    output_tokens=1,
                    cache_read_input_tokens=90,
                    cache_creation_input_tokens=5,
                ),
            ),
        )
    ]
    for index, (start, deltas) in enumerate(blocks):
        events.append(
            dict(type="content_block_start", index=index, content_block=start)
        )
        events += [
            dict(type="content_block_delta", index=index, delta=d) for d in deltas
        ]
        events.append(dict(type="content_block_stop", index=index))
    events.append(
        dict(
            type="message_delta",
            delta=dict(stop_reason=stop, stop_sequence=None),
            usage=dict(output_tokens=42),
        )
    )
    events.append(dict(type="message_stop"))
    return sse(events, named=True)


THINKING = (
    dict(type="thinking", thinking="", signature=""),
    [dict(type="signature_delta", signature="sig")],
)
TEXT = (
    dict(type="text", text=""),
    [
        dict(type="text_delta", text="Let me "),
        dict(type="text_delta", text="check."),
    ],
)
CALL = (
    dict(type="tool_use", id="t1", name="get_inventories", input={}),
    [
        dict(type="input_json_delta", partial_json='{"product": '),
        dict(type="input_json_delta", partial_json='"crude"}'),
    ],
)


def test_claude_tool_calls_keep_the_signed_blocks():
    seen = []
    subject = provider(
        "anthropic", (200, anthropic_stream("tool_use", [THINKING, TEXT, CALL])), seen
    )
    turn, said = answer(subject)
    assert "".join(said) == turn.text == "Let me check."
    assert turn.tool_calls == [
        dict(id="t1", name="get_inventories", arguments=dict(product="crude"))
    ]
    assert turn.stop == "tools"
    assert turn.usage == dict(input=105, output=42, cached=90, cache_written=5)
    assert [b["type"] for b in turn.native] == ["thinking", "text", "tool_use"]
    assert turn.native[0]["signature"] == "sig"
    request, body = seen[0]
    assert request.headers["authorization"] == "Bearer sk-test-secret"
    assert "tool_choice" not in body and "thinking" not in body
    assert body["messages"][2]["content"][0]["is_error"] is True
    # The signed blocks go back unchanged.
    follow_up = [
        dict(role="user", text="Q"),
        dict(
            role="assistant",
            text=turn.text,
            tool_calls=turn.tool_calls,
            native=turn.native,
        ),
        dict(role="tool", results=[dict(id="t1", ok=True, content="{}")]),
    ]
    answer(
        provider("anthropic", (200, anthropic_stream("end_turn", [TEXT])), seen),
        follow_up,
    )
    assert seen[1][1]["messages"][1]["content"] == turn.native


def test_a_refusal_or_a_cut_answer_runs_no_tools():
    for stop, expected in (("refusal", "refusal"), ("max_tokens", "length")):
        turn, _ = answer(
            provider("anthropic", (200, anthropic_stream(stop, [CALL])), [])
        )
        assert (turn.stop, turn.tool_calls, turn.native) == (expected, [], None)


def chunk(delta, finish=None, usage=None):
    return dict(
        id="x",
        object="chat.completion.chunk",
        created=1,
        model="model-x",
        choices=[]
        if delta is None
        else [dict(index=0, delta=delta, finish_reason=finish)],
        usage=usage,
    )


def openai_stream(arguments, finish="tool_calls"):
    call = dict(
        index=0,
        id="c1",
        type="function",
        function=dict(name="get_inventories", arguments=arguments[:5]),
        extra_content=dict(google=dict(thought_signature="abc")),
    )
    rest = dict(index=0, function=dict(arguments=arguments[5:]))
    return (
        sse(
            [
                chunk(dict(role="assistant", content="Checking.")),
                chunk(dict(tool_calls=[call])),
                chunk(dict(tool_calls=[rest])),
                chunk({}, finish),
                chunk(
                    None,
                    usage=dict(
                        prompt_tokens=50,
                        completion_tokens=7,
                        total_tokens=57,
                        prompt_tokens_details=dict(cached_tokens=20),
                    ),
                ),
            ],
            named=False,
        )
        + "data: [DONE]\n\n"
    )


@pytest.mark.parametrize(
    "kind", ["openai", "gemini", "openrouter", "ollama", "compatible"]
)
def test_openai_protocol_providers(kind):
    seen = []
    turn, said = answer(
        provider(kind, (200, openai_stream('{"product": "crude"}')), seen)
    )
    assert said == ["Checking."]
    assert turn.tool_calls == [
        dict(id="c1", name="get_inventories", arguments=dict(product="crude"))
    ]
    assert (turn.stop, turn.usage["input"], turn.usage["cached"]) == ("tools", 50, 20)
    request, body = seen[0]
    assert request.url.path.endswith("/chat/completions")
    assert ("max_completion_tokens" in body) == (kind == "openai")
    assert body["messages"][-1] == dict(
        role="tool", tool_call_id="c0", content="unavailable"
    )
    # Gemini rejects a call that comes back without its signature.
    [call] = turn.native["tool_calls"]
    assert call["extra_content"]["google"]["thought_signature"] == "abc"


def test_broken_arguments_reach_the_tool_as_invalid():
    turn, _ = answer(provider("openai", (200, openai_stream('{"product')), []))
    assert "_invalid" in turn.tool_calls[0]["arguments"]


@pytest.mark.parametrize("kind", ["openai", "anthropic", "compatible"])
@pytest.mark.parametrize("status", [400, 401, 404])
def test_errors_are_explained_without_the_key(kind, status):
    message = dict(error=dict(type="x", message="Bad key sk-test-secret"))
    with pytest.raises(ProviderError) as caught:
        answer(provider(kind, (status, json.dumps(message)), []))
    assert "sk-test-secret" not in str(caught.value)
    assert str(caught.value)
