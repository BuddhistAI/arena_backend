"""Shared task context reaches judges; stopped complete caches stay reusable."""
import copy
import hashlib
import json
import uuid
from decimal import Decimal

import pytest

from models.platform import AiAnswer, AiRun, Evaluation
from service.platform_ai import AiVotingWorker, RunCancelled
from test_platform import provider, draft, publish, cases, queue_run, drain_ai, JUDGE


CONTEXT = ('Answer in English. The questions come from Ganden Shartse within the Geluk tradition.\n'
           'Use the specified textual perspective. Return a direct answer, not a judge verdict. '
           'Do not invent citations or claim access to a reference answer.')


def stopped_source(client, headers, provider, clock, db, state="failed"):
    import database
    evaluation = publish(client, headers, draft(client, headers, methods=["ai"], prompt=CONTEXT))
    cases(client, headers, evaluation)
    queued = queue_run(client, headers, evaluation, generate_all_answers=True)

    class StopAfterAnswers(AiVotingWorker):
        def _compare(self, identifier, item):
            if state == "cancelled":
                raise RunCancelled()
            raise RuntimeError("Synthetic stop after all answers and before judging")

    assert StopAfterAnswers(database.SessionLocal, provider, clock, concurrency=1).drain() == 1
    db.expire_all()
    run = db.get(AiRun, uuid.UUID(queued["id"]))
    assert run.status == state and run.answer_count == 4 and run.answer_content_hash
    assert not any(call.model_id == JUDGE for call in provider.calls)
    return evaluation, run


@pytest.mark.parametrize("mode", ["blind", "reference"])
def test_judges_receive_exact_shared_task_context_as_quoted_history(client, user_headers, provider, clock, db, mode):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"], prompt=CONTEXT, reference_mode=mode))
    cases(client, user_headers, evaluation)
    estimate = client.post(f"/platform/evaluations/{evaluation['id']}/run-estimate",
                          json={"budget_usd": 1, "max_pairs": 2}, headers=user_headers).json()
    queued = queue_run(client, user_headers, evaluation)
    run = db.get(AiRun, uuid.UUID(queued["id"]))
    original_instructions = run.judge_instructions
    assert json.dumps(CONTEXT, ensure_ascii=False) in original_instructions
    assert "historical context only" in original_instructions
    assert "does not prove the correctness" in original_instructions
    assert run.rubric_version == hashlib.sha256(original_instructions.encode()).hexdigest()
    # Editing an evaluation later cannot change already queued prompts or judges.
    db.get(Evaluation, uuid.UUID(evaluation["id"])).prompt = "Different later instructions"
    db.commit()
    drain_ai(provider, clock)
    candidate_calls = [call for call in provider.calls if call.model_id != JUDGE]
    judge_calls = [call for call in provider.calls if call.model_id == JUDGE]
    assert len(candidate_calls) == 4 and len(judge_calls) == 2
    assert all(call.system == CONTEXT and "private reference" not in call.user for call in candidate_calls)
    assert all(call.system == original_instructions for call in judge_calls)
    assert all(("reference" in json.loads(call.user)) == (mode == "reference") for call in judge_calls)
    detail = client.get(f"/platform/runs/{queued['id']}", headers=user_headers).json()
    assert detail["status"] == "completed"
    assert Decimal(str(estimate["estimated_judge_cost_usd"])) >= Decimal(str(detail["judge_spent_usd"]))


@pytest.mark.parametrize("state", ["failed", "cancelled"])
def test_rejudge_stopped_complete_cache_without_regeneration_or_rewriting_history(client, user_headers, provider, clock, db, state):
    evaluation, source = stopped_source(client, user_headers, provider, clock, db, state)
    original = copy.deepcopy((source.status, source.spent_usd, source.cost_complete, source.judge_instructions,
                              source.answer_content_hash, source.completed_at))
    answers = {str(a.id): (a.output, a.output_sha256, copy.deepcopy(a.usage))
               for a in db.query(AiAnswer).filter_by(run_id=source.id)}
    choices = client.get(f"/platform/evaluations/{evaluation['id']}/reusable-runs", headers=user_headers).json()["items"]
    assert [item["id"] for item in choices] == [str(source.id)] and choices[0]["status"] == state
    options = {"budget_usd": 1, "max_pairs": 2, "source_run_id": str(source.id), "generate_all_answers": True}
    estimate = client.post(f"/platform/evaluations/{evaluation['id']}/run-estimate", json=options, headers=user_headers).json()
    assert estimate["cached_answers"] == 4 and Decimal(str(estimate["estimated_candidate_cost_usd"])) == 0
    corrected = queue_run(client, user_headers, evaluation, **options)
    before = len(provider.calls)
    drain_ai(provider, clock)
    db.expire_all()
    source = db.get(AiRun, source.id)
    revised = db.get(AiRun, uuid.UUID(corrected["id"]))
    assert revised.status == "completed" and revised.source_run_id == source.id and revised.candidate_spent_usd == 0
    assert revised.answer_content_hash == source.answer_content_hash and revised.pairings == source.pairings
    assert len(provider.calls[before:]) == 2 and all(c.model_id == JUDGE for c in provider.calls[before:])
    assert (source.status, source.spent_usd, source.cost_complete, source.judge_instructions,
            source.answer_content_hash, source.completed_at) == original
    assert not db.query(AiAnswer).filter_by(run_id=revised.id).count()
    assert {str(a.id): (a.output, a.output_sha256, a.usage) for a in db.query(AiAnswer).filter_by(run_id=source.id)} == answers


@pytest.mark.parametrize("damage", ["missing", "output", "aggregate", "unhashed", "active"])
def test_incomplete_changed_or_active_cache_is_never_offered_or_reused(client, user_headers, provider, clock, db, damage):
    evaluation, source = stopped_source(client, user_headers, provider, clock, db)
    answer = db.query(AiAnswer).filter_by(run_id=source.id).first()
    if damage == "missing":
        db.delete(answer)
    elif damage == "output":
        answer.output += " Changed after collection"
    elif damage == "aggregate":
        source.answer_content_hash = "0" * 64
    elif damage == "unhashed":
        source.answer_content_hash = None
    else:
        source.status = "running"
    db.commit()
    before = len(provider.calls)
    assert client.get(f"/platform/evaluations/{evaluation['id']}/reusable-runs", headers=user_headers).json()["items"] == []
    result = client.post(f"/platform/evaluations/{evaluation['id']}/run-estimate",
                         json={"budget_usd": 1, "max_pairs": 2, "source_run_id": str(source.id)}, headers=user_headers)
    assert result.status_code == 422
    assert len(provider.calls) == before and db.query(AiRun).count() == 1


def test_descendant_reuse_points_to_original_cache_and_active_origin_blocks_it(client, user_headers, provider, clock, db):
    evaluation, origin = stopped_source(client, user_headers, provider, clock, db)
    blind = queue_run(client, user_headers, evaluation, source_run_id=str(origin.id), generate_all_answers=True)
    drain_ai(provider, clock)
    reference = queue_run(client, user_headers, evaluation, source_run_id=blind["id"],
                          generate_all_answers=True, reference_mode="reference")
    before = len(provider.calls)
    drain_ai(provider, clock)
    db.expire_all()
    paired = db.get(AiRun, uuid.UUID(reference["id"]))
    assert paired.status == "completed" and paired.source_run_id == origin.id
    assert paired.candidate_spent_usd == 0 and paired.answer_content_hash == origin.answer_content_hash
    assert len(provider.calls[before:]) == 2 and all(c.model_id == JUDGE for c in provider.calls[before:])
    assert db.query(AiAnswer).count() == 4
    # A derivative's completed status cannot hide an active original source.
    db.get(AiRun, origin.id).status = "running"
    db.commit()
    assert client.get(f"/platform/evaluations/{evaluation['id']}/reusable-runs", headers=user_headers).json()["items"] == []
    result = client.post(f"/platform/evaluations/{evaluation['id']}/run-estimate",
                         json={"budget_usd": 1, "max_pairs": 2, "source_run_id": reference["id"]}, headers=user_headers)
    assert result.status_code == 422 and "original answer run" in result.text
