"""Paid failures identify the affected call without saving provider secrets."""
import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from ports.model_gateway import ModelGatewayError, ModelGatewayTimeout
from service.platform_ai import ModelCallFailure
from test_platform import provider, draft, publish, cases, queue_run, MODELS
from test_platform_ai_concurrency import worker


@pytest.mark.parametrize("cause, expected", [
    (ModelGatewayError("OpenRouter answered 429: Authorization=secret; private prompt"), "HTTP 429"),
    (ModelGatewayTimeout("sensitive request timed out"), "timed out"),
    (ModelGatewayError("model gave no output (finish reason: private-data)"), "no answer text"),
    (ModelGatewayError("OpenRouter could not be reached (ConnectionError)"), "could not be reached"),
])
def test_call_failure_only_exposes_safe_context(cause, expected):
    message = str(ModelCallFailure("vendor/model", "answer", cause))
    assert "vendor/model: candidate answer" in message and expected in message
    assert "secret" not in message and "private" not in message and "sensitive" not in message


def test_failed_run_keeps_model_and_status_without_retry_or_raw_error(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    provider.script(MODELS[0], fail="OpenRouter answered 503: Authorization=never-save-me")
    run = queue_run(client, user_headers, evaluation)
    assert worker(provider, clock, concurrency=1).drain() == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "failed" and not detail["cost_complete"]
    assert MODELS[0] in detail["error"] and "HTTP 503" in detail["error"]
    assert "never-save-me" not in detail["error"]
    assert sum(call.model_id == MODELS[0] for call in provider.calls) == 1
    assert len(provider.calls) <= len(MODELS)


def test_failed_billing_commit_keeps_budget_reserved(client, user_headers, provider, clock):
    from models.platform import AiRun
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation)
    failed = False

    def fail_once(session):
        nonlocal failed
        if not failed and any(isinstance(row, AiRun) and row.spent_usd > 0 for row in session.dirty):
            failed = True
            raise RuntimeError("sensitive-database-connection")

    event.listen(Session, "before_commit", fail_once)
    try:
        assert worker(provider, clock, concurrency=1).drain() == 1
    finally:
        event.remove(Session, "before_commit", fail_once)
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert failed and detail["status"] == "failed" and not detail["cost_complete"]
    assert "billing could not be saved" in detail["error"]
    assert "sensitive" not in detail["error"]
    assert float(detail["spent_usd"]) == 0 and len(provider.calls) == 1
