"""Immutable candidate configuration, capped provider routing and paid outputs."""
import hashlib
import json
import uuid
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ports.model_gateway import Usage
from ports.openrouter_model_gateway import price_capped_routing
from service.platform_ai import _answer_configuration, answer_fingerprint
from arena_setup import openrouter_lists  # noqa: F401
from test_openrouter_model_gateway import FakeOpenRouter, FakeResponse, SERVED, gateway
from test_platform import provider, draft, publish, cases, queue_run, drain_ai, MODELS, JUDGE
from test_platform_ai_concurrency import worker


@pytest.mark.parametrize("cap", [256, 2048, 8192, 16384])
def test_candidate_token_cap_accepts_bounded_operator_values(monkeypatch, cap):
    monkeypatch.setenv("PLATFORM_AI_ANSWER_MAX_TOKENS", str(cap))
    base, models = _answer_configuration(MODELS)
    assert base.max_tokens == cap and all(value.max_tokens == cap for value in models.values())


@pytest.mark.parametrize("cap", ["255", "16385", "8192.0", "NaN", "", "true"])
def test_invalid_token_cap_fails_configuration(monkeypatch, cap):
    monkeypatch.setenv("PLATFORM_AI_ANSWER_MAX_TOKENS", cap)
    with pytest.raises(HTTPException) as failure:
        _answer_configuration(MODELS)
    assert failure.value.status_code == 503


@pytest.mark.parametrize("overrides", [
    "not JSON", "[]", '{"vendor/model":[]}', '{"vendor/model":{"max_tokens":8192}}',
    '{"vendor/model":{"reasoning_effort":"unbounded"}}', '{"vendor/model":{"reasoning_effort":false}}',
    '{"vendor/model":{"reasoning_enabled":"false"}}', '{"vendor/model":{"reasoning_enabled":null}}',
])
def test_invalid_reasoning_overrides_fail_closed(monkeypatch, overrides):
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", overrides)
    with pytest.raises(HTTPException) as failure:
        _answer_configuration(MODELS)
    assert failure.value.status_code == 503


def test_default_fingerprint_matches_pre_cap_runs_but_effective_changes_do_not(monkeypatch):
    monkeypatch.delenv("PLATFORM_AI_ANSWER_MAX_TOKENS", raising=False)
    monkeypatch.delenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", raising=False)
    evaluation = SimpleNamespace(task="question_answer", input_language="en", output_language="en",
                                 prompt="Answer carefully.", model_ids=MODELS)
    inputs = [{"id": "q1", "input": "What is dependent origination?"}]
    legacy = {"task": "question_answer", "input_language": "en", "output_language": "en", "prompt": "Answer carefully.",
              "models": sorted(MODELS), "settings": {"temperature": 0, "max_tokens": 2048, "exclude_reasoning": True, "reasoning_effort": "low"},
              "inputs": inputs}
    old_hash = hashlib.sha256(json.dumps(legacy, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    assert answer_fingerprint(evaluation, inputs) == old_hash
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", json.dumps({"unused/model": {"reasoning_enabled": False}}))
    assert answer_fingerprint(evaluation, inputs) == old_hash
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", json.dumps({MODELS[0]: {"reasoning_enabled": False}}))
    assert answer_fingerprint(evaluation, inputs) != old_hash
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", "{}")
    monkeypatch.setenv("PLATFORM_AI_ANSWER_MAX_TOKENS", "8192")
    assert answer_fingerprint(evaluation, inputs) != old_hash


def test_queued_settings_are_immutable_and_matched_judging_reuses_full_outputs(client, user_headers, provider, clock, monkeypatch):
    third = "provider/unmodified-candidate"
    openrouter_lists(provider, {third: third})
    models = [*MODELS, third]
    overrides = {MODELS[0]: {"reasoning_effort": "none", "reasoning_enabled": False},
                 MODELS[1]: {"reasoning_effort": None, "reasoning_enabled": False}}
    monkeypatch.setenv("PLATFORM_AI_ANSWER_MAX_TOKENS", "8192")
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", json.dumps(overrides))
    blind = publish(client, user_headers, draft(client, user_headers, methods=["ai"], model_ids=models))
    cases(client, user_headers, blind)
    long_answer = "Evidence " + "x" * 20000
    provider.script(MODELS[0], output=long_answer)
    first = queue_run(client, user_headers, blind, max_pairs=6, generate_all_answers=True)
    monkeypatch.setenv("PLATFORM_AI_ANSWER_MAX_TOKENS", "256")
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", "{}")
    drain_ai(provider, clock)
    detail = client.get(f"/platform/runs/{first['id']}", headers=user_headers).json()
    assert detail["status"] == "completed" and detail["answer_count"] == 6
    assert detail["generation_settings"]["answer_max_characters"] == 65536
    assert detail["generation_settings"]["judges"]["max_tokens"] == 2048
    for call in provider.calls:
        assert call.settings.max_prompt_price == Decimal(detail["prices"][call.model_id]["input"])
        assert call.settings.max_completion_price == Decimal(detail["prices"][call.model_id]["output"])
        assert price_capped_routing(call.settings) == detail["prices"][call.model_id]["routing"]
        if call.model_id == JUDGE:
            assert call.settings.max_tokens == 2048 and call.settings.reasoning_effort == "low" and call.settings.reasoning_enabled is None
        else:
            assert call.settings.max_tokens == 8192
            expected = overrides.get(call.model_id, {"reasoning_effort": "low", "reasoning_enabled": None})
            assert call.settings.reasoning_effort == expected["reasoning_effort"]
            assert call.settings.reasoning_enabled == expected["reasoning_enabled"]
    judge_payloads = [json.loads(call.user) for call in provider.calls if call.model_id == JUDGE]
    assert any(long_answer in (payload["response_a"], payload["response_b"]) for payload in judge_payloads)
    reference = publish(client, user_headers, draft(client, user_headers, name="Reference condition", methods=["ai"], model_ids=models, reference_mode="reference"))
    cases(client, user_headers, reference)
    options = {"budget_usd": 1, "max_pairs": 6, "source_run_id": first["id"], "generate_all_answers": True}
    assert client.post(f"/platform/evaluations/{reference['id']}/run-estimate", json=options, headers=user_headers).status_code == 422
    assert client.get(f"/platform/evaluations/{reference['id']}/reusable-runs", headers=user_headers).json()["items"] == []
    monkeypatch.setenv("PLATFORM_AI_ANSWER_MAX_TOKENS", "8192")
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", json.dumps(overrides))
    estimate = client.post(f"/platform/evaluations/{reference['id']}/run-estimate", json=options, headers=user_headers).json()
    assert estimate["cached_answers"] == 6 and Decimal(estimate["estimated_candidate_cost_usd"]) == 0
    second = queue_run(client, user_headers, reference, **options)
    previous_calls = len(provider.calls)
    monkeypatch.setenv("PLATFORM_AI_ANSWER_REASONING_OVERRIDES", "invalid after queueing")
    drain_ai(provider, clock)
    paired = client.get(f"/platform/runs/{second['id']}", headers=user_headers).json()
    assert paired["status"] == "completed" and paired["answer_content_hash"] == detail["answer_content_hash"]
    assert paired["generation_settings"] == detail["generation_settings"]
    assert len(provider.calls[previous_calls:]) == 6 and all(call.model_id == JUDGE for call in provider.calls[previous_calls:])


def test_larger_token_cap_raises_quote_and_small_budget_makes_no_calls(client, user_headers, provider, clock, monkeypatch):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    body = {"budget_usd": "0.05", "max_pairs": 2}
    before = client.post(f"/platform/evaluations/{evaluation['id']}/run-estimate", json=body, headers=user_headers).json()
    monkeypatch.setenv("PLATFORM_AI_ANSWER_MAX_TOKENS", "8192")
    after = client.post(f"/platform/evaluations/{evaluation['id']}/run-estimate", json=body, headers=user_headers).json()
    delta = Decimal(str(after["estimated_candidate_cost_usd"])) - Decimal(str(before["estimated_candidate_cost_usd"]))
    assert delta == 4 * (8192 - 2048) * Decimal("0.000015")
    assert Decimal(after["estimated_judge_cost_usd"]) > Decimal(before["estimated_judge_cost_usd"])
    assert after["generation_settings"]["answer_max_characters"] == 65536 and after["prices"][JUDGE]["routing"]["max_price"]["request"] == 0
    run = queue_run(client, user_headers, evaluation, **body)
    drain_ai(provider, clock)
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "budget_exhausted" and detail["cost_complete"]
    assert provider.calls == []


def test_oversize_answers_keep_paid_output_and_cost_without_truncation_or_judging(client, user_headers, provider, clock, db):
    from models.platform import AiAnswer
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    for model in MODELS:
        provider.script(model, output="x" * 20000)
    run = queue_run(client, user_headers, evaluation)
    drain_ai(provider, clock)
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "failed" and detail["cost_complete"] and "not silently truncated" in detail["error"]
    assert detail["completed_pairs"] == 0 and len(provider.calls) == 4
    assert all(call.model_id != JUDGE for call in provider.calls)
    assert all(row.output == "x" * 20000 for row in db.query(AiAnswer).filter_by(run_id=uuid.UUID(run["id"])))
    assert Decimal(str(detail["spent_usd"])) == Decimal("0.0004")


def test_provider_without_cap_support_is_rejected_before_queueing(client, user_headers, provider, db):
    from models.platform import AiRun
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    provider.models = [replace(model, provider="Configured provider") if model.id == MODELS[0] else model for model in provider.models]
    for route in ("run-estimate", "runs"):
        result = client.post(f"/platform/evaluations/{evaluation['id']}/{route}", json={"budget_usd": 1, "max_pairs": 2}, headers=user_headers)
        assert result.status_code == 422 and "without enforceable price ceilings" in result.text
    assert provider.calls == [] and db.query(AiRun).count() == 0


def test_missing_provider_billing_keeps_the_run_budget_reserved(client, user_headers, provider, clock, monkeypatch):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation)
    missing_cost = {**SERVED, "usage": {"prompt_tokens": 31, "completion_tokens": 7}}
    transport = FakeOpenRouter(FakeResponse(200, missing_cost))
    assert worker(gateway(transport), clock, concurrency=1).drain() == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "failed" and not detail["cost_complete"]
    assert "invalid billing information" in detail["error"] and len(transport.posts) == 1
    monkeypatch.setenv("PLATFORM_AI_DAILY_BUDGET_USD", "1")
    denied = client.post(f"/platform/evaluations/{evaluation['id']}/runs", json={"budget_usd": "0.5", "max_pairs": 2}, headers=user_headers)
    assert denied.status_code == 429


def test_charge_over_its_quote_stops_even_before_the_total_run_budget_is_spent(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    for model in MODELS:
        provider.script(model, output="The original paid answer.", usage=Usage(10, 10, Decimal("0.1"), model, "Mispriced provider"))
    run = queue_run(client, user_headers, evaluation)
    assert worker(provider, clock, concurrency=1).drain() == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "failed" and detail["cost_complete"]
    assert "exceeded the reserved price ceiling" in detail["error"]
    assert len(provider.calls) == 1 and detail["answer_count"] == 1
    assert Decimal(str(detail["spent_usd"])) == Decimal("0.1")
