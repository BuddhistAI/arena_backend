"""The OpenRouter model gateway's ``complete``, against a stand-in for
OpenRouter's HTTP API (tests never call OpenRouter): what it sends, what it
reads back, and how failures, timeouts and cancellation surface."""

import threading
import time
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


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeOpenRouter:
    """Stands in for ``requests.Session``: records each POST and answers
    with ``response`` (or raises it, if it is an exception)."""

    def __init__(self, response=None):
        self.response = response if response is not None else FakeResponse(200, SERVED)
        self.posts = []

    def post(self, url, headers=None, json=None, timeout=None):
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
        ),
    )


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
