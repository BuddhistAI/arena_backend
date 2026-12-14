"""Actual empty responses and their charges remain evidence, never invented text."""
import hashlib
import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from models.platform import AiAnswer, AiRun
from ports.model_gateway import Completion, ModelGatewayError, ModelGatewayNoVisibleAnswer, Usage
from ports.openrouter_model_gateway import _completion
from ports.streamed_chat import streamed_answer
from service.platform_ai import AiVotingWorker, CANDIDATE_OUTCOME_POLICY, JUDGE_PROTOCOL, candidate_usage, reconcile_candidate_completion
from test_platform import provider, draft, publish, cases, queue_run, MODELS, JUDGE
from test_platform_ai_concurrency import worker


def empty_completion(generation_id="receipt-empty"):
    return Completion("", Usage(20, 2048, Decimal("0.0001"), MODELS[0], "Test provider",
                                finish_reason="length", reasoning_tokens=2048, generation_id=generation_id))


def empty_body(**changes):
    body = {"id": "receipt-empty", "model": MODELS[0], "provider": "Test provider",
            "choices": [{"finish_reason": "length", "message": {"content": None}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 2048, "cost": "0.0001",
                      "completion_tokens_details": {"reasoning_tokens": 2048}}}
    body.update(changes)
    return body


def test_completed_empty_remains_a_default_gateway_failure_with_a_real_receipt():
    with pytest.raises(ModelGatewayNoVisibleAnswer) as captured:
        _completion(MODELS[0], empty_body())
    assert isinstance(captured.value, ModelGatewayError)  # Existing human callers still fail.
    assert captured.value.completion == empty_completion()
    assert candidate_usage(captured.value.completion) == {
        "prompt_tokens": 20, "completion_tokens": 2048, "cost_usd": "0.0001", "served_model": MODELS[0],
        "provider": "Test provider", "finish_reason": "length", "reasoning_tokens": 2048,
        "generation_id": "receipt-empty", "outcome": "no_visible_answer", "outcome_policy": CANDIDATE_OUTCOME_POLICY,
    }


@pytest.mark.parametrize("changes", [
    {"usage": {}}, {"usage": {"cost": None}}, {"usage": {"cost": "NaN"}},
    {"choices": []}, {"choices": [{"message": {"content": ""}}]},
    {"choices": [{"finish_reason": "length", "message": {"content": ""}, "error": {"message": "failed"}}]},
])
def test_incomplete_or_unbilled_empty_is_not_a_completed_outcome(changes):
    with pytest.raises(ModelGatewayError) as captured:
        _completion(MODELS[0], empty_body(**changes))
    assert not isinstance(captured.value, ModelGatewayNoVisibleAnswer)


def test_empty_stream_without_completion_marker_is_not_a_completed_outcome():
    body = empty_body()
    choice = {"finish_reason": "length", "delta": {"content": ""}}
    lines = [b"data: " + json.dumps({**body, "choices": [choice]}).encode()]
    partial = streamed_answer("OpenRouter", lines, "/chat/completions")
    with pytest.raises(ModelGatewayError) as captured:
        _completion(MODELS[0], partial, require_billing=True)
    assert not isinstance(captured.value, ModelGatewayNoVisibleAnswer)
    finished = streamed_answer("OpenRouter", lines + [b"data: [DONE]"], "/chat/completions")
    with pytest.raises(ModelGatewayNoVisibleAnswer) as captured:
        _completion(MODELS[0], finished, require_billing=True)
    assert captured.value.completion.usage.generation_id == "receipt-empty"


class EmptyCandidateGateway:
    def __init__(self, provider, *, judge_empty=False):
        self.provider, self.judge_empty = provider, judge_empty

    def complete(self, model, *args, **kwargs):
        result = self.provider.complete(model, *args, **kwargs)
        if model == (JUDGE if self.judge_empty else MODELS[0]):
            raise ModelGatewayNoVisibleAnswer(empty_completion(generation_id="receipt-" + str(len(self.provider.calls))))
        return result


def setup(client, headers, provider, **options):
    evaluation = publish(client, headers, draft(client, headers, methods=["ai"], **options))
    cases(client, headers, evaluation)
    return evaluation, queue_run(client, headers, evaluation)


def test_candidate_empty_is_cached_and_judged_as_actual_empty_with_explicit_policy(client, user_headers, provider, clock, db):
    evaluation, run = setup(client, user_headers, provider)
    assert worker(EmptyCandidateGateway(provider), clock, concurrency=1).drain() == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "completed" and detail["cost_complete"]
    assert detail["answer_count"] == 4 and detail["visible_answer_count"] == 2 and detail["no_visible_answer_count"] == 2
    assert Decimal(str(detail["spent_usd"])) == Decimal("0.0006")
    assert detail["judging_protocol"] == JUDGE_PROTOCOL == "buddhist-ai-pairwise-v2"
    assert detail["generation_settings"]["candidate_outcome_policy"] == CANDIDATE_OUTCOME_POLICY
    answers = db.query(AiAnswer).filter_by(run_id=uuid.UUID(run["id"]), model_id=MODELS[0]).all()
    assert len(answers) == 2
    assert all(answer.output == "" and answer.output_sha256 == hashlib.sha256(b"").hexdigest() for answer in answers)
    assert all(answer.usage["outcome"] == "no_visible_answer" and answer.usage["reasoning_tokens"] == 2048 for answer in answers)
    judges = [call for call in provider.calls if call.model_id == JUDGE]
    assert len(judges) == 2 and all("If both responses are empty" in call.system for call in judges)
    assert all("" in [json.loads(call.user)["response_a"], json.loads(call.user)["response_b"]] for call in judges)
    assert "reference" not in judges[0].user
    assert all(c["usage_a"]["outcome"] in ("visible_answer", "no_visible_answer") for c in detail["comparisons"])


def test_judge_empty_still_fails_without_fabricating_a_verdict(client, user_headers, provider, clock):
    evaluation, run = setup(client, user_headers, provider)
    assert worker(EmptyCandidateGateway(provider, judge_empty=True), clock, concurrency=1).drain() == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "failed" and detail["completed_pairs"] == 0
    assert all(comparison["result"] is None for comparison in detail["comparisons"])
    assert detail["cost_complete"] and Decimal(str(detail["spent_usd"])) == Decimal("0.0005")
    invalid = detail["comparisons"][0]["judgements"][0]
    assert invalid["verdict"] is None and invalid["raw_output"] == "" and invalid["usage"]["finish_reason"] == "length"
    assert len([call for call in provider.calls if call.model_id == JUDGE]) == 1


def test_candidate_charge_and_output_survive_a_crash_after_atomic_success(client, user_headers, provider, clock, db):
    import database
    evaluation, response = setup(client, user_headers, provider)
    class CrashAfterSave(AiVotingWorker):
        def _call(self, *args, **kwargs):
            result = super()._call(*args, **kwargs)
            raise RuntimeError("crash after successful atomic commit")
    assert CrashAfterSave(database.SessionLocal, provider, clock, concurrency=1).drain() == 1
    run = db.get(AiRun, uuid.UUID(response["id"]))
    answers = db.query(AiAnswer).filter_by(run_id=run.id).all()
    assert len(answers) == run.answer_count == 1 and run.spent_usd == Decimal("0.0001")
    first_id, first_output = answers[0].id, answers[0].output
    assert worker(provider, clock, concurrency=1).drain() == 0  # No automatic retry.
    run.status, run.cancel_requested = "queued", False  # Explicit operator simulation.
    db.commit()
    assert worker(provider, clock, concurrency=1).drain() == 1
    db.expire_all()
    run = db.get(AiRun, run.id)
    assert run.status == "completed" and run.spent_usd == Decimal("0.0006") and not run.cost_complete
    assert db.get(AiAnswer, first_id).output == first_output
    assert len(provider.calls) == 6


def test_candidate_failed_atomic_commit_keeps_neither_a_charge_nor_partial_answer(client, user_headers, provider, clock, db):
    evaluation, response = setup(client, user_headers, provider)
    failed = False
    def reject_answer(session):
        nonlocal failed
        if not failed and any(isinstance(row, AiAnswer) for row in session.new):
            failed = True
            raise RuntimeError("injected unavailable database")
    event.listen(Session, "before_commit", reject_answer)
    try:
        assert worker(provider, clock, concurrency=1).drain() == 1
    finally:
        event.remove(Session, "before_commit", reject_answer)
    run = db.get(AiRun, uuid.UUID(response["id"]))
    assert failed and run.status == "failed" and not run.cost_complete
    assert run.spent_usd == 0 and run.answer_count == 0
    assert db.query(AiAnswer).filter_by(run_id=run.id).count() == 0 and len(provider.calls) == 1


def test_reconciliation_is_atomic_idempotent_preserves_unknown_cost_and_never_requeues(client, user_headers, provider, clock, db):
    evaluation, response = setup(client, user_headers, provider)
    run = db.get(AiRun, uuid.UUID(response["id"]))
    original_fingerprint, original_pairings = run.answer_set_hash, run.pairings
    run.status, run.cost_complete, run.spent_usd, run.candidate_spent_usd = "failed", False, Decimal("0.05"), Decimal("0.05")
    db.commit()
    answer, created = reconcile_candidate_completion(db, run.id, input_id="q1", model_id=MODELS[0], completion=empty_completion(), now=clock())
    assert created and answer.output == "" and answer.usage["outcome"] == "no_visible_answer"
    same, created = reconcile_candidate_completion(db, run.id, input_id="q1", model_id=MODELS[0], completion=empty_completion(), now=clock())
    assert not created and same.id == answer.id
    db.refresh(run)
    assert run.spent_usd == run.candidate_spent_usd == Decimal("0.0501")
    assert run.answer_count == 1 and run.status == "failed" and not run.cost_complete
    assert run.answer_set_hash == original_fingerprint and run.pairings == original_pairings and provider.calls == []
    with pytest.raises(ValueError, match="different candidate outcome"):
        reconcile_candidate_completion(db, run.id, input_id="q1", model_id=MODELS[0], completion=empty_completion("another-receipt"), now=clock())
    with pytest.raises(ValueError, match="already recorded for another"):
        reconcile_candidate_completion(db, run.id, input_id="q2", model_id=MODELS[0], completion=empty_completion(), now=clock())


def test_private_empty_evidence_does_not_leak_with_public_scores(client, user_headers, provider, clock):
    evaluation, run = setup(client, user_headers, provider, participant_access="team", result_visibility="public")
    worker(EmptyCandidateGateway(provider), clock, concurrency=1).drain()
    public = client.get(f"/platform/runs/{run['id']}").json()
    assert public["visible_answer_count"] == public["no_visible_answer_count"] == 2
    assert not public.get("comparisons") and "generation_settings" not in public and public["details_withheld"]
    private = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert len(private["comparisons"]) == 2
