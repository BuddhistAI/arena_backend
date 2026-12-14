"""Explicit continuation retains paid evidence; recovery never retries inference."""
import copy
import datetime
import threading
import uuid
from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from models.platform import AiAnswer, AiComparison, AiRun
from ports.model_gateway import ModelGatewayTimeout
from service.platform_ai import AiVotingWorker
from test_platform import provider, draft, publish, cases, queue_run, MODELS, JUDGE
from test_platform_ai_concurrency import worker


SECOND_JUDGE = "judge/second-independent"


class ProcessStopped(BaseException):
    pass


def configured(client, headers, provider, db, *, pairs=2, judges=None, private=False):
    if judges and SECOND_JUDGE in judges:
        provider.models.append(replace(provider.models[-1], id=SECOND_JUDGE, name=SECOND_JUDGE))
    evaluation = publish(client, headers, draft(client, headers, methods=["ai"], judge_model_ids=judges or [JUDGE],
                         participant_access="team" if private else "public", result_visibility="public"))
    cases(client, headers, evaluation)
    response = queue_run(client, headers, evaluation, max_pairs=pairs)
    run = db.get(AiRun, uuid.UUID(response["id"]))
    run.pairings = [{"input_id": "q" + str(index), "model_a": MODELS[0], "model_b": MODELS[1],
                    "judge_order": ["b", "a"]} for index in range(1, pairs + 1)]
    db.commit()
    return run.id


def explicit_requeue(db, identifier):
    """Simulate operator admission; there is deliberately no automatic API retry."""
    db.expire_all()
    run = db.get(AiRun, identifier)
    run.status, run.cancel_requested, run.completed_at = "queued", False, None
    db.commit()


def state(db, identifier):
    db.expire_all()
    run = db.get(AiRun, identifier)
    comparisons = db.query(AiComparison).filter_by(run_id=identifier).order_by(AiComparison.sequence).all()
    return run, comparisons


def test_after_first_completed_comparison_resume_skips_it_and_all_complete_is_noop(client, user_headers, provider, clock, db):
    import database
    identifier = configured(client, user_headers, provider, db)
    class StopAfterFirst(AiVotingWorker):
        def _compare(self, run_id, item):
            super()._compare(run_id, item)
            if item[0] == 1:
                raise RuntimeError("simulated process interruption after committed comparison")
    assert StopAfterFirst(database.SessionLocal, provider, clock, concurrency=1).drain() == 1
    run, comparisons = state(db, identifier)
    assert run.status == "failed" and run.completed_pairs == 1 and run.failed_pairs == 0
    original = copy.deepcopy((comparisons[0].id, comparisons[0].judgements, comparisons[0].completed_at))
    assert len(provider.calls) == 5 and run.spent_usd == Decimal("0.0005")
    assert worker(provider, clock, concurrency=1).drain() == 0
    explicit_requeue(db, identifier)
    assert worker(provider, clock, concurrency=1).drain() == 1
    run, comparisons = state(db, identifier)
    assert run.status == "completed" and (run.completed_pairs, run.failed_pairs) == (2, 0)
    assert (comparisons[0].id, comparisons[0].judgements, comparisons[0].completed_at) == original
    assert run.spent_usd == Decimal("0.0006") and run.judge_spent_usd == Decimal("0.0002")
    assert not run.cost_complete and len(provider.calls) == 6
    explicit_requeue(db, identifier)
    worker(provider, clock, concurrency=1).drain()
    run, comparisons = state(db, identifier)
    assert len(provider.calls) == 6 and run.spent_usd == Decimal("0.0006")
    assert (run.completed_pairs, run.failed_pairs) == (2, 0)


def test_reversed_two_judge_resume_keeps_normalized_vote_and_invalid_paid_attempt(client, user_headers, provider, clock, db):
    identifier = configured(client, user_headers, provider, db, pairs=1, judges=[JUDGE, SECOND_JUDGE])
    provider.script(SECOND_JUDGE, output="This is not JSON")
    worker(provider, clock, concurrency=1).drain()
    run, (comparison,) = state(db, identifier)
    assert run.status == "failed" and run.cost_complete
    assert (run.completed_pairs, run.failed_pairs) == (0, 1)
    original = copy.deepcopy(comparison.judgements)
    assert original[0]["displayed_verdict"] == "a" and original[0]["verdict"] == "b"
    assert original[1]["verdict"] is None and original[1]["raw_output"] == "This is not JSON"
    assert run.spent_usd == Decimal("0.0004")
    assert worker(provider, clock, concurrency=1).drain() == 0
    provider.script(SECOND_JUDGE, output='{"verdict":"b","reason":"The second displayed answer is better."}')
    explicit_requeue(db, identifier)
    worker(provider, clock, concurrency=1).drain()
    run, (comparison,) = state(db, identifier)
    assert comparison.judgements[:2] == original and len(comparison.judgements) == 3
    assert comparison.judgements[2]["verdict"] == "a" and comparison.result == "draw"
    assert (run.completed_pairs, run.failed_pairs) == (1, 0) and run.spent_usd == Decimal("0.0005")
    assert sum(call.model_id == JUDGE for call in provider.calls) == 1
    assert sum(call.model_id == SECOND_JUDGE for call in provider.calls) == 2
    assert "Invalid" in comparison.error or "valid verdict" in comparison.error


def test_crash_after_atomic_judge_save_recovers_then_finalizes_without_rebilling_and_keeps_privacy(client, user_headers, provider, clock, db):
    import database
    identifier = configured(client, user_headers, provider, db, pairs=1, private=True)
    class StopAfterSavedVote(AiVotingWorker):
        def _call(self, *args, **kwargs):
            result = super()._call(*args, **kwargs)
            if kwargs["kind"] == "judge":
                raise ProcessStopped()
            return result
    process = StopAfterSavedVote(database.SessionLocal, provider, clock, concurrency=1)
    with pytest.raises(ProcessStopped):
        process.drain()
    run, (comparison,) = state(db, identifier)
    assert run.status == "running" and comparison.status == "pending"
    assert len(comparison.judgements) == 1 and run.spent_usd == Decimal("0.0003")
    original = copy.deepcopy(comparison.judgements)
    clock.advance(datetime.timedelta(minutes=7))
    process.recover_interrupted()
    assert worker(provider, clock).drain() == 0
    public = client.get(f"/platform/runs/{identifier}").json()
    assert public["details_withheld"] and public["comparisons"] == [] and "judge_instructions" not in public
    owner = client.get(f"/platform/runs/{identifier}", headers=user_headers).json()
    assert owner["comparisons"][0]["judgements"] == original
    explicit_requeue(db, identifier)
    worker(provider, clock, concurrency=1).drain()
    run, (comparison,) = state(db, identifier)
    assert run.status == "completed" and comparison.status == "completed"
    assert comparison.judgements == original and len(provider.calls) == 3
    assert run.spent_usd == Decimal("0.0003") and not run.cost_complete
    assert client.get(f"/platform/runs/{identifier}").json()["comparisons"] == []


def test_failed_atomic_judge_commit_leaves_uncertain_checkpoint_without_charge_or_vote(client, user_headers, provider, clock, db):
    identifier = configured(client, user_headers, provider, db, pairs=1)
    injected = False
    def reject_judge_commit(session):
        nonlocal injected
        if not injected and any(isinstance(row, AiRun) and row.judge_spent_usd > 0 for row in session.dirty):
            injected = True
            raise RuntimeError("injected unavailable database")
    event.listen(Session, "before_commit", reject_judge_commit)
    try:
        worker(provider, clock, concurrency=1).drain()
    finally:
        event.remove(Session, "before_commit", reject_judge_commit)
    run, (comparison,) = state(db, identifier)
    assert injected and run.status == "failed" and not run.cost_complete
    assert comparison.status == "uncertain" and comparison.judgements == []
    assert run.spent_usd == Decimal("0.0002") and run.judge_spent_usd == 0
    assert (run.completed_pairs, run.failed_pairs) == (0, 1)
    explicit_requeue(db, identifier)
    worker(provider, clock, concurrency=1).drain()
    run, (comparison,) = state(db, identifier)
    assert len(provider.calls) == 3 and run.status == "failed" and "Reconcile" in run.error
    assert comparison.status == "uncertain" and run.spent_usd == Decimal("0.0002")


def test_crash_during_judge_call_is_not_silently_retried_after_recovery(client, user_headers, provider, clock, db):
    identifier = configured(client, user_headers, provider, db, pairs=1)
    class InterruptGateway:
        def complete(self, model, *args, **kwargs):
            result = provider.complete(model, *args, **kwargs)
            if model == JUDGE:
                raise ProcessStopped()
            return result
    process = worker(InterruptGateway(), clock, concurrency=1)
    with pytest.raises(ProcessStopped):
        process.drain()
    run, (comparison,) = state(db, identifier)
    assert comparison.status == "calling" and comparison.judgements == []
    clock.advance(datetime.timedelta(minutes=7))
    worker(provider, clock).recover_interrupted()
    run, (comparison,) = state(db, identifier)
    assert run.status == "failed" and not run.cost_complete and comparison.status == "uncertain"
    assert worker(provider, clock).drain() == 0
    explicit_requeue(db, identifier)
    worker(provider, clock).drain()
    assert len(provider.calls) == 3
    run, _ = state(db, identifier)
    assert run.failed_pairs == 1 and run.status == "failed"


def test_cancellation_keeps_first_comparison_and_explicit_resume_only_judges_remaining_pair(client, user_headers, provider, clock, db):
    import database
    identifier = configured(client, user_headers, provider, db)
    class CancelAfterFirst(AiVotingWorker):
        def _compare(self, run_id, item):
            super()._compare(run_id, item)
            if item[0] == 1:
                with self.session_factory() as local:
                    local.get(AiRun, run_id).cancel_requested = True
                    local.commit()
    CancelAfterFirst(database.SessionLocal, provider, clock, concurrency=1).drain()
    run, comparisons = state(db, identifier)
    assert run.status == "cancelled" and run.completed_pairs == 1 and len(provider.calls) == 5
    first = copy.deepcopy(comparisons[0].judgements)
    explicit_requeue(db, identifier)
    worker(provider, clock, concurrency=1).drain()
    run, comparisons = state(db, identifier)
    assert run.status == "completed" and (run.completed_pairs, run.failed_pairs) == (2, 0)
    assert comparisons[0].judgements == first and len(provider.calls) == 6


@pytest.mark.parametrize("change", ["model_pair", "input_text", "order", "cached_output", "missing_answer", "snapshot", "request_hash", "result"])
def test_changed_saved_evidence_stops_before_any_replacement_call(client, user_headers, provider, clock, db, change):
    identifier = configured(client, user_headers, provider, db, pairs=1)
    worker(provider, clock, concurrency=1).drain()
    run, (comparison,) = state(db, identifier)
    if change == "model_pair": comparison.model_a = MODELS[1]
    elif change == "input_text": comparison.input_text += " changed"
    elif change in ("cached_output", "missing_answer"):
        answer = db.query(AiAnswer).filter_by(run_id=identifier).first()
        if change == "cached_output": answer.output += " changed"
        else: db.delete(answer)
    elif change == "snapshot": comparison.output_a += " changed"
    elif change == "result": comparison.result = "draw"
    else:
        entries = copy.deepcopy(comparison.judgements)
        if change == "order": entries[0]["order"] = ["a", "b"]
        else: entries[0]["request_sha256"] = "f" * 64
        comparison.judgements = entries
    db.commit()
    explicit_requeue(db, identifier)
    worker(provider, clock, concurrency=1).drain()
    run, _ = state(db, identifier)
    assert run.status == "failed" and len(provider.calls) == 3


def test_parallel_failure_retains_inflight_success_and_only_unknown_attempt_needs_review(client, user_headers, provider, clock, db):
    identifier = configured(client, user_headers, provider, db)
    entered = threading.Barrier(2)
    class OneJudgeFails:
        def complete(self, model, system, user, settings, **kwargs):
            result = provider.complete(model, system, user, settings, **kwargs)
            if model == JUDGE:
                entered.wait(timeout=5)
                if "Explain the two truths." in user:
                    raise ModelGatewayTimeout("sensitive provider request")
            return result
    worker(OneJudgeFails(), clock, concurrency=2).drain()
    run, comparisons = state(db, identifier)
    assert run.status == "failed" and not run.cost_complete and (run.completed_pairs, run.failed_pairs) == (1, 1)
    assert [row.status for row in comparisons] == ["uncertain", "completed"]
    assert run.spent_usd == Decimal("0.0005") and len(provider.calls) == 6
    completed = copy.deepcopy(comparisons[1].judgements)
    assert worker(provider, clock).drain() == 0
    # Explicit operator receipt review, not an action the worker performs.
    comparisons[0].status = "failed"
    db.commit()
    explicit_requeue(db, identifier)
    worker(provider, clock, concurrency=1).drain()
    run, comparisons = state(db, identifier)
    assert (run.completed_pairs, run.failed_pairs) == (2, 0) and run.spent_usd == Decimal("0.0006")
    assert not run.cost_complete and comparisons[1].judgements == completed and len(provider.calls) == 7


def test_run_statistics_distinguish_unicode_whitespace_without_loading_output_text(client, user_headers, provider, clock, db):
    identifier = configured(client, user_headers, provider, db)
    provider.script(MODELS[0], output="\t\n\u3000\u2003\xa0")
    worker(provider, clock).drain()
    statements = []
    def record(_connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.startswith("SELECT") and "length(trim(" in statement:
            statements.append(statement)
    event.listen(db.bind, "before_cursor_execute", record)
    try:
        result = client.get(f"/platform/runs/{identifier}").json()
    finally:
        event.remove(db.bind, "before_cursor_execute", record)
    assert result["visible_answer_count"] == result["no_visible_answer_count"] == 2
    assert statements
