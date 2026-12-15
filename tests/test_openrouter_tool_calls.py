"""The OpenRouter model gateway's ``complete_turn``, against the stand-in of
``test_openrouter_model_gateway``: what it sends, and how tool calls that
come in pieces are put together."""

import json
from decimal import Decimal

import pytest

from ports.model_gateway import GENERATION_SETTINGS, ModelGatewayError, Tool, ToolCall, tool_result
from ports.openrouter_model_gateway import _gateway_model
from ports.provider_config import parse_provider_config
from ports.routing_model_gateway import RoutingModelGateway
from ports.streamed_chat_model_gateway import StreamedChatModelGateway
from test_openrouter_model_gateway import SERVED, FakeOpenRouter, FakeResponse, gateway

TOOL = Tool("run_script", "Run a script.", {"type": "object", "properties": {}})
MESSAGES = [{"role": "system", "content": "Translate."}, {"role": "user", "content": "བོད།"}]


class StreamedResponse(FakeResponse):
    """A 200 whose stream is exactly ``chunks``."""

    def __init__(self, *chunks, done=True):
        super().__init__(200, None)
        self.lines = [b"data: " + json.dumps(chunk).encode() for chunk in chunks] + ([b"data: [DONE]"] if done else [])

    def iter_lines(self):
        return iter(self.lines)


def delta(finish_reason=None, **fields):
    return {"id": "gen-1", "model": "m", "provider": "P", "choices": [{"delta": fields, "finish_reason": finish_reason}]}


def piece(index, arguments, **start):
    function = {"arguments": arguments, **({"name": start["name"]} if start else {})}
    return {"index": index, "function": function, **({"id": start["id"]} if start else {})}


USAGE = {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 4, "cost": 0.002}}
TWO_CALLS = [
    delta(content="Let me check.", reasoning_details=[{"type": "reasoning.text", "index": 0, "text": "I sh"}]),
    delta(reasoning_details=[{"type": "reasoning.text", "index": 0, "text": "ould", "signature": "sig"}]),
    delta(reasoning_details=[{"type": "reasoning.encrypted", "index": 1, "data": "abc"}]),
    delta(tool_calls=[piece(0, "", id="call-a", name="run_script")]),
    delta(tool_calls=[piece(0, '{"path": ')]),
    delta(tool_calls=[piece(0, '"a.py"}'), piece(1, '{"path": "b.py"}', id="call-b", name="run_script")]),
    delta(finish_reason="tool_calls"),
    USAGE,
]


def turn(openrouter, messages=MESSAGES, **options):
    return gateway(openrouter).complete_turn("openai/gpt-5", messages, GENERATION_SETTINGS, [TOOL], **options)


def test_tool_calls_that_come_in_pieces_are_put_together():
    result = turn(FakeOpenRouter(StreamedResponse(*TWO_CALLS)))

    assert result.tool_calls == (
        ToolCall("call-a", "run_script", '{"path": "a.py"}'),
        ToolCall("call-b", "run_script", '{"path": "b.py"}'),
    )
    assert result.output == "Let me check."
    assert (result.usage.prompt_tokens, result.usage.cost_usd) == (9, Decimal("0.002"))


def test_the_next_turn_sends_the_calls_and_the_reasoning_back():
    first = turn(FakeOpenRouter(StreamedResponse(*TWO_CALLS)))
    openrouter = FakeOpenRouter()
    results = [tool_result(call, "{}") for call in first.tool_calls]

    answer = turn(openrouter, [*MESSAGES, first.message, *results], may_call_tools=False)

    assert (answer.output, answer.tool_calls) == ("Greetings.", ())
    [post] = openrouter.posts
    assert post["json"]["tool_choice"] == "none"
    assert post["json"]["tools"] == [
        {"type": "function", "function": {
            "name": "run_script", "description": "Run a script.", "parameters": {"type": "object", "properties": {}},
        }}
    ]
    assert post["json"]["messages"][2:] == [
        {
            "role": "assistant",
            "content": "Let me check.",
            "tool_calls": [
                {"id": "call-a", "type": "function", "function": {"name": "run_script", "arguments": '{"path": "a.py"}'}},
                {"id": "call-b", "type": "function", "function": {"name": "run_script", "arguments": '{"path": "b.py"}'}},
            ],
            "reasoning_details": [
                {"type": "reasoning.text", "index": 0, "text": "I should", "signature": "sig"},
                {"type": "reasoning.encrypted", "index": 1, "data": "abc"},
            ],
        },
        {"role": "tool", "tool_call_id": "call-a", "content": "{}"},
        {"role": "tool", "tool_call_id": "call-b", "content": "{}"},
    ]


def test_a_turn_is_sent_like_a_completion_but_asks_for_the_reasoning():
    openrouter = FakeOpenRouter()

    turn(openrouter)

    sent = openrouter.posts[0]["json"]
    assert sent["messages"] == MESSAGES
    assert sent["tool_choice"] == "auto"
    assert sent["reasoning"] == {"exclude": False}
    assert (sent["temperature"], sent["max_tokens"], sent["stream"]) == (0, 4096, True)


def test_calls_that_were_cut_off_or_failed_are_errors():
    with pytest.raises(ModelGatewayError, match="cut off"):
        turn(FakeOpenRouter(StreamedResponse(*TWO_CALLS[:5], done=False)))
    failing = {"choices": [{"delta": {}, "error": {"message": "overloaded"}}]}
    with pytest.raises(ModelGatewayError, match="overloaded"):
        turn(FakeOpenRouter(StreamedResponse(*TWO_CALLS[:6], failing)))


@pytest.mark.parametrize("supported, can", [(["tools", "temperature"], True), (["temperature"], False), (None, False)])
def test_a_listed_model_supports_tools_if_openrouter_says_so(supported, can):
    assert _gateway_model({"id": "a/b", "supported_parameters": supported}).supports_tools is can


def test_a_turn_goes_to_the_provider_that_lists_the_model():
    config = parse_provider_config(json.dumps([{
        "name": "Monlam", "base_url": "https://monlam.test", "chat_path": "/chat", "key_variable": "MONLAM_API_KEY",
        "key_header": "X-API-Key", "model_field": "model_name",
        "models": [{"id": "monlam/melong-2.8", "model_name": "melong", "display_name": "Melong",
                    "prompt_price_per_million": "1", "completion_price_per_million": "2", "released_at": "2026-12-01"}],
    }]))
    openrouter = FakeOpenRouter(FakeResponse(200, SERVED))
    monlam = StreamedChatModelGateway(config[0], api_key="k", session=FakeOpenRouter())
    routing = RoutingModelGateway(gateway(openrouter), [monlam], config)

    assert routing.complete_turn("openai/gpt-5", MESSAGES, GENERATION_SETTINGS, [TOOL]).output == "Greetings."
    with pytest.raises(ModelGatewayError, match="Monlam does not support tool calling"):
        routing.complete_turn("monlam/melong-2.8", MESSAGES, GENERATION_SETTINGS, [TOOL])
    assert len(openrouter.posts) == 1
    assert not any(model.supports_tools for model in monlam.list_models())
