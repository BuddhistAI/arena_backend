"""The in-memory model gateway honours the model gateway port's contract for
``complete``: scripted per model id, typed errors for failure and timeout,
and cancellation, which the Battle worker uses to stop one side when the
other fails."""

import threading
import time
from decimal import Decimal

import pytest

from ports.model_gateway import (
    GENERATION_SETTINGS,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayTimeout,
    Usage,
)


def _wait_until(condition, seconds=2.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.005)


def complete(gateway, model_id, cancel=None):
    return gateway.complete(model_id, system="Translate.", user="ཀ", settings=GENERATION_SETTINGS, cancel=cancel)


def test_each_model_answers_as_scripted_and_unscripted_models_answer_anyway(model_gateway):
    usage = Usage(
        prompt_tokens=3, completion_tokens=2, cost_usd=Decimal("0.00002"), served_model="a/one-v2", provider="P"
    )
    model_gateway.script("a/one", output="Ka.", usage=usage)

    assert complete(model_gateway, "a/one").output == "Ka."
    assert complete(model_gateway, "a/one").usage == usage
    assert complete(model_gateway, "b/two").output == "b/two translation of: ཀ"


def test_a_failure_and_a_timeout_are_distinct_errors(model_gateway):
    model_gateway.script("a/one", fail="provider error")
    model_gateway.script("b/two", timeout=True)

    with pytest.raises(ModelGatewayError, match="provider error") as failure:
        complete(model_gateway, "a/one")
    assert not isinstance(failure.value, ModelGatewayTimeout)
    with pytest.raises(ModelGatewayTimeout):
        complete(model_gateway, "b/two")


def test_a_call_cancelled_before_it_starts_is_not_answered(model_gateway):
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(ModelGatewayCancelled):
        complete(model_gateway, "a/one", cancel=cancel)
    assert model_gateway.cancelled == ["a/one"]


def test_a_hanging_model_stops_as_soon_as_its_call_is_cancelled(model_gateway):
    model_gateway.script("a/one", hang=True)
    cancel = threading.Event()
    outcome = []

    def side_a():
        try:
            complete(model_gateway, "a/one", cancel=cancel)
        except ModelGatewayError as exc:
            outcome.append(exc)

    thread = threading.Thread(target=side_a)
    thread.start()
    _wait_until(lambda: model_gateway.calls)  # side A is waiting for its model
    cancel.set()  # side B failed
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert isinstance(outcome[0], ModelGatewayCancelled)
    assert model_gateway.cancelled == ["a/one"]
