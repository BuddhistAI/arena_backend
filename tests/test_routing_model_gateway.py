"""The model gateway as production builds it from the environment: OpenRouter
plus the inference providers configured in ``ARENA_MODEL_PROVIDERS``
(ADR 0005), against a stand-in HTTP session (tests never call OpenRouter or
Monlam): what each call sends, where it goes, and what comes back."""

import json
import threading
import time
from datetime import datetime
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
from ports.routing_model_gateway import RoutingModelGateway
from test_openrouter_model_gateway import SERVED, HangingResponse, server_sent_events

MONLAM = {
    "name": "Monlam",
    "base_url": "https://monlam.test",
    "chat_path": "/api/v1/ai/chat/stream",
    "key_variable": "MONLAM_API_KEY",
    "key_header": "X-API-Key",
    "key_prefix": "",
    "model_field": "model_name",
    "models": [
        {
            "id": "monlam/melong-2.8",
            "model_name": "melong-2.8",
            "display_name": "Monlam Melong 2.8",
            "prompt_price_per_million": "0.80",
            "completion_price_per_million": "2.16",
            "released_at": "2026-10-01",
        }
    ],
}

MONLAM_CHAT = "https://monlam.test/api/v1/ai/chat/stream"
OPENROUTER_CHAT = "https://openrouter.test/api/v1/chat/completions"

OPENROUTER_MODELS = {
    "data": [
        {
            "id": "openai/gpt-5",
            "name": "OpenAI: GPT-5",
            "created": 1754587800,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "pricing": {"prompt": "0.00000125", "completion": "0.00001"},
        }
    ]
}


def monlam_events(*chunks):
    """Monlam's stream: OpenAI-style ``data:`` lines, as given."""
    lines = []
    for chunk in chunks:
        lines += [b"data: " + json.dumps(chunk).encode(), b""]
    return lines


MONLAM_ANSWER = monlam_events(
    {"choices": [{"delta": {"content": "Greet"}}]},
    {"choices": [{"delta": {"content": "ings."}, "finish_reason": "stop"}]},
    {"type": "usage", "cost": "0.000123", "service_request_id": "req-1"},
)


class StreamedResponse:
    """A streamed answer: ``iter_lines`` gives a 200's lines, ``json`` an
    error answer's body."""

    def __init__(self, status_code=200, lines=(), body=None):
        self.status_code = status_code
        self._lines = list(lines)
        self._body = body
        self.closed = False

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body

    def iter_lines(self):
        return iter(self._lines)

    def close(self):
        self.closed = True


class FakeSession:
    """Stands in for ``requests.Session``: OpenRouter's model list on GET,
    and on POST the answer set for that URL (or raises it, if it is an
    exception), recording every POST."""

    def __init__(self):
        self.posts = []
        self.answers = {
            MONLAM_CHAT: StreamedResponse(lines=MONLAM_ANSWER),
            OPENROUTER_CHAT: StreamedResponse(lines=server_sent_events(SERVED)),
        }
        self.release = threading.Event()
        self.release.set()

    def get(self, url, headers=None, timeout=None):
        assert url == "https://openrouter.test/api/v1/models"
        response = StreamedResponse(body=OPENROUTER_MODELS)
        return response

    def post(self, url, headers=None, json=None, timeout=None, stream=False):
        self.release.wait(5)
        self.posts.append({"url": url, "headers": headers, "json": json, "stream": stream})
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


ENVIRONMENT = {
    "OPENROUTER_API_KEY": "sk-or-test",
    "OPENROUTER_BASE_URL": "https://openrouter.test/api/v1",
    "OPENROUTER_APP_TITLE": "Arena tests",
    "OPENROUTER_APP_URL": "https://arena.test",
    "MONLAM_API_KEY": "monlam-secret-key",
}


def gateway(session, providers=(MONLAM,), **options):
    environ = dict(ENVIRONMENT, ARENA_MODEL_PROVIDERS=json.dumps(list(providers)))
    return RoutingModelGateway.from_env(environ, session=session, **options)


def complete(gateway, model_id="monlam/melong-2.8", cancel=None):
    return gateway.complete(
        model_id, system="Translate into English.", user="བཀྲ་ཤིས།", settings=GENERATION_SETTINGS, cancel=cancel
    )


def test_a_monlam_model_is_asked_on_monlams_chat_path_with_its_key_model_name_and_the_arena_settings():
    session = FakeSession()

    complete(gateway(session))

    [post] = session.posts
    assert post["url"] == "https://monlam.test/api/v1/ai/chat/stream"
    assert post["headers"] == {"X-API-Key": "monlam-secret-key"}
    assert post["json"] == {
        "model_name": "melong-2.8",
        "messages": [
            {"role": "system", "content": "Translate into English."},
            {"role": "user", "content": "བཀྲ་ཤིས།"},
        ],
        "temperature": 0,
        "max_tokens": 4096,
    }
    assert post["stream"] is True


def test_monlams_answer_comes_back_with_the_cost_its_final_usage_event_reports():
    assert complete(gateway(FakeSession())) == Completion(
        output="Greetings.",
        usage=Usage(
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=Decimal("0.000123"),
            served_model="melong-2.8",
            provider="Monlam",
        ),
    )


def test_without_a_reported_cost_the_tokens_are_charged_at_the_configured_prices():
    session = FakeSession()
    session.answers[MONLAM_CHAT] = StreamedResponse(
        lines=monlam_events(
            {"model": "melong-2.8-20261001", "choices": [{"delta": {"content": "Greetings."}}]},
            {"type": "usage", "prompt_tokens": 1000, "completion_tokens": 500},
        )
    )

    usage = complete(gateway(session)).usage

    # 1000 * $0.80 / M + 500 * $2.16 / M
    assert (usage.prompt_tokens, usage.completion_tokens, usage.cost_usd) == (1000, 500, Decimal("0.00188"))
    assert usage.served_model == "melong-2.8-20261001"


def test_without_a_reported_cost_or_token_counts_the_cost_is_zero():
    session = FakeSession()
    session.answers[MONLAM_CHAT] = StreamedResponse(
        lines=monlam_events({"choices": [{"delta": {"content": "Greetings."}}]})
    )

    assert complete(gateway(session)).usage.cost_usd == 0


def test_an_openrouter_id_still_goes_to_openrouter_exactly_as_before():
    session = FakeSession()

    completion = complete(gateway(session), model_id="openai/gpt-5")

    [post] = session.posts
    assert post == {
        "url": "https://openrouter.test/api/v1/chat/completions",
        "headers": {
            "Authorization": "Bearer sk-or-test",
            "X-Title": "Arena tests",
            "HTTP-Referer": "https://arena.test",
        },
        "json": {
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
        },
        "stream": True,
    }
    assert completion.usage == Usage(
        prompt_tokens=31,
        completion_tokens=7,
        cost_usd=Decimal("0.000109"),
        served_model="openai/gpt-5-2025-08-07",
        provider="OpenAI",
    )


def test_the_model_list_is_openrouters_plus_the_configured_models_each_with_its_provider():
    models = {model.id: model for model in gateway(FakeSession()).list_models()}

    assert list(models) == ["openai/gpt-5", "monlam/melong-2.8"]
    assert models["openai/gpt-5"].provider == "OpenRouter"
    melong = models["monlam/melong-2.8"]
    assert (melong.name, melong.provider) == ("Monlam Melong 2.8", "Monlam")
    assert (melong.prompt_price, melong.completion_price) == (Decimal("0.00000080"), Decimal("0.00000216"))
    assert melong.released_at == datetime(2026, 10, 1)
    assert melong.is_text_model and not melong.is_free_variant


def test_a_provider_with_an_openai_style_key_and_extra_fields_gets_them_in_every_call():
    hosted = {
        **MONLAM,
        "name": "Mitra",
        "base_url": "https://mitra.test/v1/",
        "chat_path": "/chat/completions",
        "key_variable": "MITRA_API_KEY",
        "key_header": "Authorization",
        "key_prefix": "Bearer ",
        "model_field": "model",
        "extra_body": {"stream": True},
        "models": [
            {**MONLAM["models"][0], "id": "mitra/mitra-qwen35-it", "model_name": "buddhist-nlp/mitra-qwen35-it"}
        ],
    }
    session = FakeSession()
    session.answers["https://mitra.test/v1/chat/completions"] = StreamedResponse(lines=MONLAM_ANSWER)
    environ = dict(ENVIRONMENT, MITRA_API_KEY="mitra-key", ARENA_MODEL_PROVIDERS=json.dumps([hosted]))

    completion = complete(RoutingModelGateway.from_env(environ, session=session), model_id="mitra/mitra-qwen35-it")

    [post] = session.posts
    assert post["headers"] == {"Authorization": "Bearer mitra-key"}
    assert post["json"]["model"] == "buddhist-nlp/mitra-qwen35-it"
    assert post["json"]["stream"] is True
    assert completion.usage.provider == "Mitra"


@pytest.mark.parametrize(
    "status, body, reason",
    [
        (429, {"detail": "Monthly quota exceeded."}, "Monthly quota exceeded."),
        (401, {"error": {"message": "Invalid API key"}}, "Invalid API key"),
        (422, {"detail": [{"loc": ["body", "messages"], "msg": "Field required"}]}, "Field required"),
    ],
)
def test_an_error_answer_is_a_failure_with_monlams_reason_and_is_not_retried(status, body, reason):
    session = FakeSession()
    session.answers[MONLAM_CHAT] = StreamedResponse(status, body=body)

    with pytest.raises(ModelGatewayError) as failure:
        complete(gateway(session))

    assert not isinstance(failure.value, ModelGatewayTimeout)
    assert str(failure.value) == f"Monlam answered {status}: {reason}"
    assert len(session.posts) == 1


def test_an_answer_without_text_is_a_failure():
    session = FakeSession()
    session.answers[MONLAM_CHAT] = StreamedResponse(lines=monlam_events({"type": "usage", "cost": "0"}))

    with pytest.raises(ModelGatewayError, match="monlam/melong-2.8 gave no output"):
        complete(gateway(session))


def test_monlam_out_of_reach_is_a_failure_naming_monlam():
    session = FakeSession()
    session.answers[MONLAM_CHAT] = requests.ConnectionError("refused")

    with pytest.raises(ModelGatewayError, match="^Monlam could not be reached"):
        complete(gateway(session))


def test_a_monlam_model_that_answers_too_late_is_a_timeout():
    session = FakeSession()
    session.release.clear()
    started = time.monotonic()

    try:
        with pytest.raises(ModelGatewayTimeout):
            complete(gateway(session, completion_timeout=0.05))
    finally:
        session.release.set()

    assert time.monotonic() - started < 1


def test_cancelling_a_monlam_call_whose_answer_is_still_coming_closes_the_connection():
    session = FakeSession()
    session.answers[MONLAM_CHAT] = response = HangingResponse()
    cancel = threading.Event()
    threading.Timer(0.05, cancel.set).start()  # the other side of the Battle failed
    started = time.monotonic()

    with pytest.raises(ModelGatewayCancelled):
        complete(gateway(session), cancel=cancel)

    assert time.monotonic() - started < 1
    assert response.connection_closed.wait(1)
    assert not response.body_read


def test_a_monlam_call_that_times_out_closes_the_connection():
    session = FakeSession()
    session.answers[MONLAM_CHAT] = response = HangingResponse()

    with pytest.raises(ModelGatewayTimeout):
        complete(gateway(session, completion_timeout=0.05))

    assert response.connection_closed.wait(1)


def test_a_monlam_call_cancelled_before_it_starts_sends_nothing():
    session = FakeSession()
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(ModelGatewayCancelled):
        complete(gateway(session), cancel=cancel)

    assert session.posts == []


@pytest.mark.parametrize(
    "answer",
    [
        StreamedResponse(401, body={"detail": "Invalid API key"}),
        requests.ConnectionError("refused"),
        StreamedResponse(lines=[b"data: {not json"]),
    ],
)
def test_the_monlam_key_is_never_in_the_gateways_repr_or_its_errors(answer):
    session = FakeSession()
    session.answers[MONLAM_CHAT] = answer
    routing = gateway(session)

    with pytest.raises(ModelGatewayError) as failure:
        complete(routing)

    assert "monlam-secret-key" not in repr(routing)
    assert "monlam-secret-key" not in str(failure.value)
