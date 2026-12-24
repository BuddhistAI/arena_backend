"""The OpenRouter model gateway's ``complete``, against a stand-in for
OpenRouter's HTTP API (tests never call OpenRouter): what it sends, what it
reads back, and how failures, timeouts and cancellation surface."""

import json
import threading
import time
from dataclasses import replace
from decimal import Decimal

import pytest
import requests

from ports.model_gateway import (
    GENERATION_SETTINGS,
    Completion,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayTimeout,
    Usage,
)
from ports.openrouter_model_gateway import OpenRouterModelGateway

SERVED = {
    "id": "gen-1",
    "model": "openai/gpt-5-2025-08-07",
    "provider": "OpenAI",
    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Greetings."}}],
    "usage": {"prompt_tokens": 31, "completion_tokens": 7, "total_tokens": 38, "cost": 0.000109},
}


def server_sent_events(body):
    """``body``, an unstreamed chat completion, as OpenRouter streams it:
    a keep-alive comment, one chunk whose choices carry a ``delta``, then
    ``[DONE]``. An exception stands for a chunk that is not JSON."""
    if isinstance(body, Exception):
        return [b"data: {not json"]
    chunk = dict(body)
    if isinstance(body.get("choices"), list):
        chunk["choices"] = [
            {**{k: v for k, v in choice.items() if k != "message"}, "delta": choice.get("message") or {}}
            for choice in body["choices"]
        ]
    return [b": OPENROUTER PROCESSING", b"", b"data: " + json.dumps(chunk).encode(), b"", b"data: [DONE]"]


class FakeResponse:
    """A streamed answer: ``iter_lines`` gives a 200's events, ``json`` an
    error answer's body."""

    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

        self.closed = False

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    def iter_lines(self):
        return iter(server_sent_events(self._body))

    def close(self):
        self.closed = True


class FakeOpenRouter:
    """Stands in for ``requests.Session``: records each POST and answers
    with ``response`` (or raises it, if it is an exception)."""

    def __init__(self, response=None):
        self.response = response if response is not None else FakeResponse(200, SERVED)
        self.posts = []

    def post(self, url, headers=None, json=None, timeout=None, stream=False):
        self.posts.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class SlowOpenRouter(FakeOpenRouter):
    """Answers only once ``release`` is set."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def post(self, *args, **kwargs):
        self.release.wait(5)
        return super().post(*args, **kwargs)


class HangingResponse(FakeResponse):
    """An answer whose headers are in but whose body is still being
    generated: reading it blocks until the connection is closed."""

    def __init__(self):
        super().__init__(200, SERVED)
        self.connection_closed = threading.Event()
        self.body_read = False

    def iter_lines(self):
        if self.connection_closed.wait(5):
            raise requests.ConnectionError("connection closed")
        self.body_read = True
        return super().iter_lines()

    def close(self):
        super().close()
        self.connection_closed.set()


@pytest.fixture
def slow_openrouter():
    openrouter = SlowOpenRouter()
    yield openrouter
    openrouter.release.set()


def gateway(openrouter, **options):
    return OpenRouterModelGateway(
        api_key="sk-or-test",
        base_url="https://openrouter.test/api/v1",
        app_title="Arena tests",
        app_url="https://arena.test",
        session=openrouter,
        **options,
    )


def complete(gateway, model_id="openai/gpt-5", cancel=None):
    return gateway.complete(
        model_id, system="Translate into English.", user="བཀྲ་ཤིས།", settings=GENERATION_SETTINGS, cancel=cancel
    )


def test_one_chat_completion_is_requested_with_the_two_messages_and_the_arena_settings():
    openrouter = FakeOpenRouter()

    complete(gateway(openrouter))

    [post] = openrouter.posts
    assert post["url"] == "https://openrouter.test/api/v1/chat/completions"
    assert post["headers"] == {
        "Authorization": "Bearer sk-or-test",
        "X-Title": "Arena tests",
        "HTTP-Referer": "https://arena.test",
    }
    assert post["json"] == {
        "model": "openai/gpt-5",
        "messages": [
            {"role": "system", "content": "Translate into English."},
            {"role": "user", "content": "བཀྲ་ཤིས།"},
        ],
        "temperature": 0,
        "max_tokens": 4096,
        "reasoning": {"exclude": True},
        "usage": {"include": True},
        "stream": True,
    }


def test_the_output_and_openrouters_usage_accounting_come_back():
    assert complete(gateway(FakeOpenRouter())) == Completion(
        output="Greetings.",
        usage=Usage(
            prompt_tokens=31,
            completion_tokens=7,
            cost_usd=Decimal("0.000109"),
            served_model="openai/gpt-5-2025-08-07",
            provider="OpenAI",
            finish_reason="stop",
            generation_id="gen-1",
        ),
    )


def test_capped_requests_send_saved_token_prices_in_millions_and_never_fallback():
    openrouter = FakeOpenRouter()
    settings = replace(GENERATION_SETTINGS, max_tokens=8192, reasoning_effort="none", reasoning_enabled=False,
                       max_prompt_price=Decimal("0.0000002813"), max_completion_price=Decimal("0.0000012505"))
    gateway(openrouter).complete("tencent/hy4", "System", "Question", settings)
    [post] = openrouter.posts
    assert post["json"]["provider"] == {"sort": "price", "allow_fallbacks": False,
        "max_price": {"prompt": 0.2813, "completion": 1.2505, "request": 0}}
    assert post["json"]["reasoning"] == {"exclude": True, "effort": "none", "enabled": False}
    assert post["json"]["max_tokens"] == 8192


def test_disabled_reasoning_with_unset_effort_does_not_send_an_effort():
    openrouter = FakeOpenRouter()
    gateway(openrouter).complete("bytedance-seed/seed-2-1-turbo", "System", "Question",
                                replace(GENERATION_SETTINGS, reasoning_enabled=False))
    assert openrouter.posts[0]["json"]["reasoning"] == {"exclude": True, "enabled": False}


@pytest.mark.parametrize("prompt, completion", [
    (None, Decimal("1")), (Decimal("1"), None), (Decimal("-1"), Decimal("1")),
    (Decimal("NaN"), Decimal("1")), (Decimal("1"), Decimal("Infinity")),
    (True, Decimal("1")), (Decimal("1e999"), Decimal("1")),
])
def test_invalid_or_partial_price_caps_fail_before_http(prompt, completion):
    openrouter = FakeOpenRouter()
    with pytest.raises(ModelGatewayError, match="Price ceilings"):
        gateway(openrouter).complete("openai/gpt-5", "System", "Question",
            replace(GENERATION_SETTINGS, max_prompt_price=prompt, max_completion_price=completion))
    assert openrouter.posts == []


def test_no_route_within_ceiling_is_not_retried_without_the_cap():
    openrouter = FakeOpenRouter(FakeResponse(404, {"error": {"message": "No providers meet max_price."}}))
    settings = replace(GENERATION_SETTINGS, max_prompt_price=Decimal("0.000001"), max_completion_price=Decimal("0.000002"))
    with pytest.raises(ModelGatewayError, match="answered 404"):
        gateway(openrouter).complete("openai/gpt-5", "System", "Question", settings)
    assert len(openrouter.posts) == 1 and openrouter.posts[0]["json"]["provider"]["max_price"]["completion"] == 2


@pytest.mark.parametrize("reported", [None, "not-a-price", "NaN", "Infinity", -1, True])
def test_capped_requests_do_not_turn_missing_or_invalid_billing_into_zero(reported):
    usage = {**SERVED["usage"], "cost": reported}
    if reported is None:
        usage.pop("cost")
    openrouter = FakeOpenRouter(FakeResponse(200, {**SERVED, "usage": usage}))
    with pytest.raises(ModelGatewayError, match="invalid billing information"):
        gateway(openrouter).complete("openai/gpt-5", "System", "Question",
            replace(GENERATION_SETTINGS, max_prompt_price=Decimal("0.000001"), max_completion_price=Decimal("0.000002")))
    assert len(openrouter.posts) == 1


def test_explicitly_reported_zero_billing_is_valid_for_a_capped_request():
    openrouter = FakeOpenRouter(FakeResponse(200, {**SERVED, "usage": {**SERVED["usage"], "cost": 0}}))
    result = gateway(openrouter).complete("openai/gpt-5", "System", "Question",
        replace(GENERATION_SETTINGS, max_prompt_price=Decimal("0"), max_completion_price=Decimal("0")))
    assert result.usage.cost_usd == 0
    assert openrouter.posts[0]["json"]["provider"]["max_price"] == {"prompt": 0, "completion": 0, "request": 0}


def test_an_output_streamed_in_pieces_comes_back_whole():
    class PiecewiseResponse(FakeResponse):
        def iter_lines(self):
            chunks = [
                {"id": SERVED["id"], "model": SERVED["model"], "provider": "OpenAI", "choices": [{"delta": {"content": "Greet"}}]},
                {"choices": [{"delta": {"content": "ings."}, "finish_reason": "stop"}]},
                {"choices": [], "usage": SERVED["usage"]},
            ]
            for chunk in chunks:
                yield b"data: " + json.dumps(chunk).encode()
                yield b""
            yield b"data: [DONE]"

    assert complete(gateway(FakeOpenRouter(PiecewiseResponse(200, None)))) == complete(gateway(FakeOpenRouter()))


def test_an_error_answer_is_a_failure_with_openrouters_reason_and_is_not_retried():
    openrouter = FakeOpenRouter(
        FakeResponse(404, {"error": {"code": 404, "message": "No endpoints found for openai/gpt-5."}})
    )

    with pytest.raises(ModelGatewayError) as failure:
        complete(gateway(openrouter))

    assert not isinstance(failure.value, ModelGatewayTimeout)
    assert str(failure.value) == "OpenRouter answered 404: No endpoints found for openai/gpt-5."
    assert len(openrouter.posts) == 1


@pytest.mark.parametrize(
    "body, reason",
    [
        ({"error": {"code": 502, "message": "Provider returned error"}}, "Provider returned error"),
        (
            {**SERVED, "choices": [{"error": {"code": 500, "message": "stream cut"}, "message": {"content": ""}}]},
            "stream cut",
        ),
        ({**SERVED, "choices": [{"finish_reason": "length", "message": {"content": None}}]}, "no output"),
        ({**SERVED, "choices": []}, "no output"),
        (ValueError("not JSON"), "invalid JSON"),
    ],
)
def test_an_ok_answer_without_an_output_is_a_failure(body, reason):
    with pytest.raises(ModelGatewayError, match=reason):
        complete(gateway(FakeOpenRouter(FakeResponse(200, body))))


def test_openrouter_out_of_reach_is_a_failure():
    with pytest.raises(ModelGatewayError, match="could not be reached") as failure:
        complete(gateway(FakeOpenRouter(requests.ConnectionError("refused"))))

    assert not isinstance(failure.value, ModelGatewayTimeout)


def test_a_read_timeout_is_a_timeout():
    with pytest.raises(ModelGatewayTimeout):
        complete(gateway(FakeOpenRouter(requests.ReadTimeout("slow"))))


def test_a_model_that_answers_too_late_overall_is_a_timeout(slow_openrouter):
    started = time.monotonic()

    with pytest.raises(ModelGatewayTimeout):
        complete(gateway(slow_openrouter, completion_timeout=0.05))

    assert time.monotonic() - started < 1


def test_a_cancelled_call_stops_waiting_at_once(slow_openrouter):
    cancel = threading.Event()
    threading.Timer(0.05, cancel.set).start()  # the other side of the Battle failed
    started = time.monotonic()

    with pytest.raises(ModelGatewayCancelled):
        complete(gateway(slow_openrouter), cancel=cancel)

    assert time.monotonic() - started < 1


def test_a_call_cancelled_before_it_starts_sends_nothing():
    openrouter = FakeOpenRouter()
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(ModelGatewayCancelled):
        complete(gateway(openrouter), cancel=cancel)

    assert openrouter.posts == []


def test_cancelling_a_call_whose_answer_is_still_coming_closes_the_connection():
    response = HangingResponse()
    cancel = threading.Event()
    threading.Timer(0.05, cancel.set).start()
    started = time.monotonic()

    with pytest.raises(ModelGatewayCancelled):
        complete(gateway(FakeOpenRouter(response)), cancel=cancel)

    assert time.monotonic() - started < 1
    assert response.connection_closed.wait(1)
    assert not response.body_read


def test_cancelling_a_call_before_openrouter_answers_closes_the_connection_once_it_does(slow_openrouter):
    response = HangingResponse()
    slow_openrouter.response = response
    cancel = threading.Event()
    threading.Timer(0.05, cancel.set).start()

    with pytest.raises(ModelGatewayCancelled):
        complete(gateway(slow_openrouter), cancel=cancel)
    slow_openrouter.release.set()

    assert response.connection_closed.wait(1)
    assert not response.body_read


def test_a_call_that_times_out_closes_the_connection():
    response = HangingResponse()

    with pytest.raises(ModelGatewayTimeout):
        complete(gateway(FakeOpenRouter(response), completion_timeout=0.05))

    assert response.connection_closed.wait(1)


class SpeechOpenRouter:
    """Answers the calls about recordings, one answer after the other."""

    def __init__(self, *answers, prices=None):
        self.answers, self.prices, self.posts, self.gets = list(answers), prices or {}, [], []

    def post(self, url, headers=None, json=None, timeout=None, stream=False):
        self.posts.append((url, dict(json)))
        return FakeResponse(*self.answers.pop(0))

    def get(self, url, headers=None, timeout=None):
        self.gets.append(url)
        if url.endswith("/audio/transcriptions/models"):
            return FakeResponse(200, {"data": [{"id": name, "name": name.upper()} for name in self.prices]})
        name = url.split("/models/")[1].removesuffix("/endpoints")
        endpoints = [{"pricing": {"prompt": p, "completion": c}} for p, c in self.prices[name]]
        return FakeResponse(200, {"data": {"endpoints": endpoints}})


def test_a_recording_is_written_out_and_its_cost_comes_back():
    router = SpeechOpenRouter((200, {"text": " bkra shis ", "usage": {"seconds": 9, "cost": 0.0005}}))
    answer = gateway(router).transcribe("openai/whisper-1", b"sound", "mp3", "bo")
    assert (answer.output, answer.usage.cost_usd) == ("bkra shis", Decimal("0.0005"))
    url, body = router.posts[0]
    assert url.endswith("/audio/transcriptions")
    assert body == {"model": "openai/whisper-1", "input_audio": {"data": "c291bmQ=", "format": "mp3"}, "language": "bo"}


def test_a_model_that_refuses_the_language_is_asked_once_without_it():
    router = SpeechOpenRouter((400, {"error": {"message": "language"}}), (200, {"text": "x", "usage": {"cost": 0}}))
    assert gateway(router).transcribe("a/b", b"s", "wav", "bo").output == "x"
    assert ["language" in body for _, body in router.posts] == [True, False]
    router = SpeechOpenRouter((400, {}), (400, {"error": {"message": "bad sound"}}))
    with pytest.raises(ModelGatewayError, match="bad sound"):
        gateway(router).transcribe("a/b", b"s", "wav", "bo")
    router = SpeechOpenRouter((502, {}))
    with pytest.raises(ModelGatewayError):
        gateway(router).transcribe("a/b", b"s", "wav", "bo")
    assert len(router.posts) == 1


def test_speech_models_have_their_highest_price_and_unclear_ones_are_left_out():
    router = SpeechOpenRouter(prices={
        "a/seconds": [("0.00001", "0"), ("0.00003", "0")], "a/tokens": [("0.000002", "0.000012")],
        "a/hour": [("0.36", "0")], "a/free": [("0", "0")], "a/none": []})
    asked = gateway(router)
    asked.base_url = "https://speech.test/v1"  # its own place in the hour-long memory
    found = {model.id: model for model in asked.list_speech_models()}
    assert set(found) == {"a/seconds", "a/tokens"}
    assert found["a/seconds"].second_price == Decimal("0.00003")
    assert (found["a/tokens"].prompt_price, found["a/tokens"].second_price) == (Decimal("0.000002"), 0)
    asked.list_speech_models()
    assert len(router.gets) == 6


def test_an_image_goes_with_the_instruction_in_one_message():
    router = FakeOpenRouter()
    settings = replace(GENERATION_SETTINGS, max_prompt_price=Decimal("0.000001"), max_completion_price=Decimal("0.000002"))
    assert gateway(router).read_image("a/b", "Write it out", b"png", "image/png", settings).output == "Greetings."
    [body] = [post["json"] for post in router.posts]
    assert body["messages"] == [{"role": "user", "content": [
        {"type": "text", "text": "Write it out"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,cG5n"}}]}]
    assert body["provider"]["allow_fallbacks"] is False
