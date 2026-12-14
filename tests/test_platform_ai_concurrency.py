"""Bounded inference admission, cancellation and accounting under real threads."""
import datetime
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from test_platform import provider, draft, publish, cases, queue_run, MODELS, JUDGE
from ports.model_gateway import Usage


class Gate:
    def __init__(self, provider, count):
        self.provider, self.count = provider, count
        self.entered, self.release = threading.Event(), threading.Event()
        self.lock = threading.Lock()
        self.active = self.maximum = self.started = 0

    def complete(self, *args, **kwargs):
        with self.lock:
            self.active += 1
            self.started += 1
            self.maximum = max(self.maximum, self.active)
            if self.started >= self.count:
                self.entered.set()
        try:
            assert self.release.wait(8), "Test did not release in-flight model calls"
            return self.provider.complete(*args, **kwargs)
        finally:
            with self.lock:
                self.active -= 1


def worker(gateway, clock, concurrency=4):
    import database
    from service.platform_ai import AiVotingWorker
    return AiVotingWorker(database.SessionLocal, gateway, clock, concurrency=concurrency)


def test_worker_bounds_calls_and_counts_every_completed_call(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation)
    gate = Gate(provider, 4)
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(worker(gate, clock).drain)
        assert gate.entered.wait(8)
        gate.release.set()
        assert task.result(timeout=12) == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert gate.maximum == 4 and len(provider.calls) == 6
    assert detail["status"] == "completed" and detail["answer_count"] == 4
    assert Decimal(str(detail["spent_usd"])) == Decimal("0.0006")
    assert Decimal(str(detail["candidate_spent_usd"])) == Decimal("0.0004")
    assert Decimal(str(detail["judge_spent_usd"])) == Decimal("0.0002")


def test_parallel_quotes_cannot_spend_the_same_remaining_budget(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    for model in MODELS:
        provider.script(model, output="A bounded answer", usage=Usage(10, 10, Decimal("0.03"), model, "Fake"))
    run = queue_run(client, user_headers, evaluation, budget_usd="0.07")
    assert worker(provider, clock).drain() == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "budget_exhausted"
    assert len(provider.calls) == 2 and all(call.model_id != JUDGE for call in provider.calls)
    assert Decimal(str(detail["spent_usd"])) == Decimal("0.06")
    assert detail["cost_complete"] and detail["answer_count"] == 2


@pytest.mark.parametrize("failure", [False, True])
def test_cancel_or_provider_failure_waits_for_inflight_costs_without_new_calls(client, user_headers, provider, clock, failure):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    if failure:
        provider.script(MODELS[0], fail="Authorization=must-never-be-persisted")
    run = queue_run(client, user_headers, evaluation)
    gate = Gate(provider, 2)
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(worker(gate, clock, concurrency=2).drain)
        assert gate.entered.wait(8)
        if not failure:
            assert client.post(f"/platform/runs/{run['id']}/cancel", headers=user_headers).status_code == 200
        gate.release.set()
        assert task.result(timeout=12) == 1
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == ("failed" if failure else "cancelled")
    assert len(provider.calls) == 2
    assert detail["answer_count"] == (1 if failure else 2)
    assert Decimal(str(detail["spent_usd"])) == (Decimal("0.0001") if failure else Decimal("0.0002"))
    assert detail["cost_complete"] is not failure
    assert "must-never-be-persisted" not in detail["error"]


def test_old_queued_budget_stays_reserved_across_month_and_day_boundaries(client, user_headers, provider, clock, monkeypatch):
    first = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    second = publish(client, user_headers, draft(client, user_headers, methods=["ai"], name="Another study"))
    cases(client, user_headers, first)
    cases(client, user_headers, second)
    clock.set(datetime.datetime(2026, 11, 30, 23, 59))
    queue_run(client, user_headers, first, budget_usd=1)
    clock.set(datetime.datetime(2026, 12, 1, 0, 1))
    monkeypatch.setenv("PLATFORM_AI_MONTHLY_BUDGET_USD", "1.5")
    result = client.post(f"/platform/evaluations/{second['id']}/runs", json={"budget_usd": 1, "max_pairs": 2}, headers=user_headers)
    assert result.status_code == 429 and "monthly" in result.text
    monkeypatch.setenv("PLATFORM_AI_MONTHLY_BUDGET_USD", "100")
    monkeypatch.setenv("PLATFORM_AI_DAILY_BUDGET_USD", "1.5")
    result = client.post(f"/platform/evaluations/{second['id']}/runs", json={"budget_usd": 1, "max_pairs": 2}, headers=user_headers)
    assert result.status_code == 429 and "daily platform" in result.text
    assert provider.calls == []


def test_repeated_recovery_fails_only_stale_claims(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation)
    process = worker(provider, clock)
    assert process.claim() == uuid.UUID(run["id"])
    process.recover_interrupted()  # A quick restart must not steal a live claim.
    assert client.get(f"/platform/runs/{run['id']}").json()["status"] == "running"
    clock.advance(datetime.timedelta(minutes=7))
    process.recover_interrupted()  # The periodic sweep can now reclaim its budget safely.
    detail = client.get(f"/platform/runs/{run['id']}").json()
    assert detail["status"] == "failed" and not detail["cost_complete"]
    assert provider.calls == []


def test_postgres_replicas_cannot_admit_the_same_remaining_platform_budget(client, user_headers, provider, clock, db, monkeypatch):
    import database
    from fastapi import HTTPException
    from models import User
    from models.platform import Evaluation, AiRun
    from schemas.platform import AiRunCreate
    from service.platform_ai import queue
    if db.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL advisory lock test")
    evaluations = [publish(client, user_headers, draft(client, user_headers, methods=["ai"], name=f"Replica study {i}")) for i in range(2)]
    for evaluation in evaluations:
        cases(client, user_headers, evaluation)
    monkeypatch.setenv("PLATFORM_AI_MONTHLY_BUDGET_USD", "1")
    owner_id = user_headers["Authorization"].removeprefix("Bearer ")
    barrier = threading.Barrier(2)
    def submit(evaluation):
        with database.SessionLocal() as local:
            owner = local.get(User, owner_id)
            row = local.get(Evaluation, uuid.UUID(evaluation["id"]))
            barrier.wait(timeout=5)
            try:
                queue(local, row, AiRunCreate(budget_usd="0.75", max_pairs=2), owner, clock(), provider)
                return 202
            except HTTPException as error:
                return error.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(submit, evaluations))
    assert sorted(statuses) == [202, 429]
    assert db.query(AiRun).count() == 1 and provider.calls == []


def test_postgres_replicas_claim_a_queued_run_only_once(client, user_headers, provider, clock, db):
    if db.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL SKIP LOCKED claim test")
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation)
    barrier = threading.Barrier(2)
    def claim(_):
        instance = worker(provider, clock)
        barrier.wait(timeout=5)
        return instance.claim()
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, range(2)))
    assert claims.count(uuid.UUID(run["id"])) == 1 and claims.count(None) == 1
    assert provider.calls == []
