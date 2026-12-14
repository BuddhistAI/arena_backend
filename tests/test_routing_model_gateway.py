"""The model gateway as production builds it from the environment: OpenRouter
plus the inference providers configured in ``ARENA_MODEL_PROVIDERS``
(ADR 0005), against a stand-in HTTP session (tests never call OpenRouter or
Monlam): what each call sends, where it goes, and what comes back."""

import dataclasses
import json
import logging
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
    ModelGatewayNotConfigured,
    ModelGatewayTimeout,
    Usage,
)
from ports.provider_config import ProviderConfigError, parse_provider_config
from ports.routing_model_gateway import RoutingModelGateway
from ports.streamed_chat_model_gateway import StreamedChatModelGateway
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


def test_configured_provider_rejects_unenforceable_price_caps_before_http():
    session = FakeSession()
    settings = dataclasses.replace(GENERATION_SETTINGS, max_prompt_price=Decimal("0.00000080"),
                                   max_completion_price=Decimal("0.00000216"))
    with pytest.raises(ModelGatewayError, match="does not support enforceable price ceilings"):
        gateway(session).complete("monlam/melong-2.8", "System", "Question", settings)
    assert session.posts == []


@pytest.mark.parametrize("configured, expected", [(None, 120), ("30", 30), ("300", 300)])
def test_operator_completion_deadline_is_sent_to_openrouter_and_configured_providers(configured, expected):
    class Deadlines(FakeSession):
        def __init__(self):
            super().__init__()
            self.deadlines = []
        def post(self, *args, timeout=None, **kwargs):
            self.deadlines.append(timeout)
            return super().post(*args, timeout=timeout, **kwargs)
    session = Deadlines()
    environ = dict(ENVIRONMENT, ARENA_MODEL_PROVIDERS=json.dumps([MONLAM]))
    if configured is not None:
        environ["ARENA_COMPLETION_TIMEOUT_SECONDS"] = configured
    routing = RoutingModelGateway.from_env(environ, session=session)
    assert routing.openrouter.completion_timeout == routing.providers[0].completion_timeout == expected
    complete(routing, model_id="openai/gpt-5")
    complete(routing)
    assert session.deadlines == [expected, expected]


@pytest.mark.parametrize("invalid", ["29", "301", "600", "300.5", "NaN", "", "unlimited"])
def test_invalid_operator_deadline_is_rejected_before_any_http(invalid):
    class NoNetwork(FakeSession):
        def get(self, *args, **kwargs):
            raise AssertionError("Invalid settings must not contact a provider")
    session = NoNetwork()
    environ = dict(ENVIRONMENT, ARENA_MODEL_PROVIDERS=json.dumps([MONLAM]), ARENA_COMPLETION_TIMEOUT_SECONDS=invalid)
    with pytest.raises(ProviderConfigError, match="between 30 and 300"):
        RoutingModelGateway.from_env(environ, session=session)
    assert session.posts == []


def test_explicit_test_deadline_can_override_the_operator_default():
    environ = dict(ENVIRONMENT, ARENA_MODEL_PROVIDERS=json.dumps([MONLAM]), ARENA_COMPLETION_TIMEOUT_SECONDS="300")
    routing = RoutingModelGateway.from_env(environ, session=FakeSession(), completion_timeout=0.05)
    assert routing.openrouter.completion_timeout == routing.providers[0].completion_timeout == 0.05


@pytest.mark.parametrize("model_id,url", [("monlam/melong-2.8", MONLAM_CHAT), ("openai/gpt-5", OPENROUTER_CHAT)])
def test_cancellation_stays_prompt_with_the_long_operator_deadline(model_id, url):
    session = FakeSession()
    session.answers[url] = response = HangingResponse()
    environ = dict(ENVIRONMENT, ARENA_MODEL_PROVIDERS=json.dumps([MONLAM]), ARENA_COMPLETION_TIMEOUT_SECONDS="300")
    routing = RoutingModelGateway.from_env(environ, session=session)
    cancel = threading.Event()
    threading.Timer(0.05, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(ModelGatewayCancelled):
        complete(routing, model_id=model_id, cancel=cancel)
    assert time.monotonic() - started < 1 and response.connection_closed.wait(1)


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


@pytest.mark.parametrize("cost", ["n/a", "", {"usd": 1}, "NaN", "-0.5"])
def test_a_malformed_reported_cost_is_ignored_and_the_tokens_are_charged_at_the_configured_prices(cost):
    session = FakeSession()
    session.answers[MONLAM_CHAT] = StreamedResponse(
        lines=monlam_events(
            {"choices": [{"delta": {"content": "Greetings."}}]},
            {"type": "usage", "prompt_tokens": 1000, "completion_tokens": 500, "cost": cost},
        )
    )

    assert complete(gateway(session)).usage.cost_usd == Decimal("0.00188")


def test_a_malformed_reported_cost_without_token_counts_is_zero():
    session = FakeSession()
    session.answers[MONLAM_CHAT] = StreamedResponse(
        lines=monlam_events({"choices": [{"delta": {"content": "Greetings."}}]}, {"type": "usage", "cost": "n/a"})
    )

    assert complete(gateway(session)).usage.cost_usd == 0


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
        finish_reason="stop",
        generation_id="gen-1",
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


def test_extra_fields_never_replace_the_arenas_own_request_fields():
    # The config refuses such extra fields; a provider built without that
    # check still sends the Arena's values.
    [provider] = parse_provider_config(json.dumps([MONLAM]))
    provider = dataclasses.replace(
        provider,
        extra_body={"model_name": "melong-3", "messages": [], "temperature": 1, "max_tokens": 1, "top_p": 0.9},
    )
    session = FakeSession()

    complete(StreamedChatModelGateway(provider, api_key="monlam-secret-key", session=session))

    [post] = session.posts
    assert post["json"] == {
        "top_p": 0.9,
        "model_name": "melong-2.8",
        "messages": [
            {"role": "system", "content": "Translate into English."},
            {"role": "user", "content": "བཀྲ་ཤིས།"},
        ],
        "temperature": 0,
        "max_tokens": 4096,
    }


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


def environment_without(*variables, providers=(MONLAM,)):
    environ = dict(ENVIRONMENT, ARENA_MODEL_PROVIDERS=json.dumps(list(providers)))
    for variable in variables:
        del environ[variable]
    return environ


def test_without_monlams_key_its_models_are_left_out_and_the_log_warns_once_naming_the_variable(caplog):
    with caplog.at_level(logging.WARNING):
        routing = RoutingModelGateway.from_env(environment_without("MONLAM_API_KEY"), session=FakeSession())
        listed = [routing.list_models(), routing.list_models()]

    assert [[model.id for model in models] for models in listed] == [["openai/gpt-5"], ["openai/gpt-5"]]
    [warning] = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert "Monlam" in warning.getMessage() and "MONLAM_API_KEY" in warning.getMessage()


def test_without_openrouters_key_monlam_alone_is_listed_and_answers():
    session = FakeSession()
    routing = RoutingModelGateway.from_env(environment_without("OPENROUTER_API_KEY"), session=session)

    assert [model.id for model in routing.list_models()] == ["monlam/melong-2.8"]
    assert complete(routing).output == "Greetings."
    assert [post["url"] for post in session.posts] == [MONLAM_CHAT]


def test_without_openrouters_key_an_openrouter_id_fails_like_any_gateway_error_and_sends_nothing():
    session = FakeSession()
    routing = RoutingModelGateway.from_env(environment_without("OPENROUTER_API_KEY"), session=session)

    with pytest.raises(ModelGatewayError, match="OPENROUTER_API_KEY is not set"):
        complete(routing, model_id="openai/gpt-5")

    assert session.posts == []


@pytest.mark.parametrize("providers", [(MONLAM,), ()])
def test_with_no_inference_provider_key_the_gateway_is_not_configured(providers):
    environ = environment_without("OPENROUTER_API_KEY", "MONLAM_API_KEY", providers=providers)

    with pytest.raises(ModelGatewayNotConfigured, match="no inference provider configured"):
        RoutingModelGateway.from_env(environ, session=FakeSession())


def test_calling_a_model_whose_provider_has_no_key_is_a_gateway_error_and_sends_nothing():
    session = FakeSession()
    routing = RoutingModelGateway.from_env(environment_without("MONLAM_API_KEY"), session=session)

    with pytest.raises(ModelGatewayError) as failure:
        complete(routing)

    assert "MONLAM_API_KEY is not set" in str(failure.value)
    assert session.posts == []


def without(entry, key):
    return {name: value for name, value in entry.items() if name != key}


MELONG = MONLAM["models"][0]


@pytest.mark.parametrize(
    "value, message",
    [
        ('[{"name": "Monlam",', "ARENA_MODEL_PROVIDERS is not valid JSON"),
        (json.dumps(MONLAM), "ARENA_MODEL_PROVIDERS must be a list of providers"),
        (json.dumps([without(MONLAM, "chat_path")]), 'provider 1 (Monlam) has no "chat_path"'),
        (json.dumps([without(MONLAM, "name")]), 'provider 1 has no "name"'),
        (
            json.dumps([{**MONLAM, "models": [without(MELONG, "model_name")]}]),
            'provider 1 (Monlam), model 1 (monlam/melong-2.8) has no "model_name"',
        ),
        (
            json.dumps([{**MONLAM, "models": [{**MELONG, "prompt_price_per_million": "cheap"}]}]),
            'provider 1 (Monlam), model 1 (monlam/melong-2.8) has an invalid "prompt_price_per_million"',
        ),
        (
            json.dumps([{**MONLAM, "models": [{**MELONG, "released_at": "October"}]}]),
            'provider 1 (Monlam), model 1 (monlam/melong-2.8) has an invalid "released_at"',
        ),
        (
            json.dumps([MONLAM, {**MONLAM, "name": "Monlam again"}]),
            "provider 2 (Monlam again), model 1: monlam/melong-2.8 is configured twice",
        ),
        (
            json.dumps([{**MONLAM, "extra_body": {"temperature": 1, "top_p": 0.9}}]),
            'provider 1 (Monlam) has "extra_body" fields the Arena sets itself: temperature',
        ),
        (
            json.dumps([{**MONLAM, "extra_body": {"messages": [], "max_tokens": 10}}]),
            'provider 1 (Monlam) has "extra_body" fields the Arena sets itself: max_tokens, messages',
        ),
        (
            json.dumps([{**MONLAM, "extra_body": {"model_name": "melong-3"}}]),
            'provider 1 (Monlam) has "extra_body" fields the Arena sets itself: model_name',
        ),
    ],
    ids=[
        "invalid JSON",
        "not a list",
        "provider field missing",
        "provider name missing",
        "model field missing",
        "invalid price",
        "invalid release date",
        "duplicate Arena id",
        "extra field overriding the temperature",
        "extra fields overriding the messages and max tokens",
        "extra field overriding the model field",
    ],
)
def test_a_malformed_provider_config_is_refused_naming_the_entry(value, message):
    environ = dict(ENVIRONMENT, ARENA_MODEL_PROVIDERS=value)

    with pytest.raises(ProviderConfigError) as refusal:
        RoutingModelGateway.from_env(environ, session=FakeSession())

    assert message in str(refusal.value)


@pytest.mark.parametrize("arena_id", ["openai/gpt-5", "openai/melong-2.8", "openai"])
def test_an_arena_id_with_a_prefix_openrouter_uses_is_refused_naming_the_entry(arena_id):
    clashing = {**MONLAM, "models": [{**MELONG, "id": arena_id}]}

    with pytest.raises(ProviderConfigError) as refusal:
        gateway(FakeSession(), providers=[clashing])

    assert f'provider 1 (Monlam), model 1: {arena_id} starts with "openai", a prefix OpenRouter uses' in str(
        refusal.value
    )


class OpenRouterLists(FakeSession):
    """OpenRouter's model list: as ``OPENROUTER_MODELS`` at first, then with
    ``later`` too; if ``down_at_first``, it cannot be fetched the first
    time."""

    def __init__(self, later=(), down_at_first=False):
        super().__init__()
        self.gets = 0
        self.later = later
        self.down_at_first = down_at_first

    def get(self, url, headers=None, timeout=None):
        self.gets += 1
        if self.gets == 1 and self.down_at_first:
            raise requests.ConnectionError("refused")
        listed = OPENROUTER_MODELS["data"] + ([] if self.gets == 1 else [openrouter_model(i) for i in self.later])
        return StreamedResponse(body={"data": listed})


def openrouter_model(model_id):
    return {**OPENROUTER_MODELS["data"][0], "id": model_id, "name": model_id}


TWO_MONLAM_MODELS = {
    **MONLAM,
    "models": [MELONG, {**MELONG, "id": "monlam-beta/melong-3", "model_name": "melong-3"}],
}


def listed_ids(routing):
    return [model.id for model in routing.list_models()]


def test_an_arena_id_openrouter_clashes_with_later_is_left_out_of_the_list_and_logged_once(caplog):
    # OpenRouter starts listing a model under Monlam's prefix after startup.
    routing = gateway(OpenRouterLists(later=["monlam/melong-2.8-instruct"]), providers=[TWO_MONLAM_MODELS])

    with caplog.at_level(logging.ERROR):
        listings = [listed_ids(routing), listed_ids(routing)]

    assert listings == [["openai/gpt-5", "monlam/melong-2.8-instruct", "monlam-beta/melong-3"]] * 2
    [error] = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert 'provider 1 (Monlam), model 1: monlam/melong-2.8 starts with "monlam", a prefix OpenRouter uses' in (
        error.getMessage()
    )


def test_if_openrouter_is_down_at_startup_a_clashing_arena_id_is_left_out_of_later_listings(caplog):
    clashing = {**TWO_MONLAM_MODELS, "models": [{**MELONG, "id": "openai/gpt-5"}, TWO_MONLAM_MODELS["models"][1]]}
    with caplog.at_level(logging.WARNING):
        routing = gateway(OpenRouterLists(down_at_first=True), providers=[clashing])

    assert "not yet checked against OpenRouter" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        ids = listed_ids(routing)

    assert ids == ["openai/gpt-5", "monlam-beta/melong-3"]
    assert "provider 1 (Monlam), model 1: openai/gpt-5 starts with \"openai\"" in caplog.text
