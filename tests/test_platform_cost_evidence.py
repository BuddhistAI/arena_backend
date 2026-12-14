"""Unreconciled source billing cannot become a public value recommendation.

All candidate/judge calls use the existing fake provider and disposable test DB.
"""
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from models.platform import AiRun
from service.platform_catalogue import _candidate_cost_complete, recommendations
from test_platform import provider, draft, publish, contribute, accept, queue_run, drain_ai, JUDGE


@pytest.fixture
def paired_runs(client, user_headers, provider, clock):
    provider.script(JUDGE, output='{"verdict":"draw","reason":"Both synthetic answers meet the criteria."}')
    rows = [{"id": f"q-{index}", "input": f"Synthetic question {index}", "reference": f"Synthetic reference {index}"} for index in range(10)]
    blind = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    accept(client, user_headers, contribute(client, user_headers, blind, *rows))
    source = queue_run(client, user_headers, blind, max_pairs=10, generate_all_answers=True)
    drain_ai(provider, clock)
    reference = publish(client, user_headers, draft(client, user_headers, methods=["ai"], name="Paired reference evaluation", reference_mode="reference"))
    accept(client, user_headers, contribute(client, user_headers, reference, *rows))
    paired = queue_run(client, user_headers, reference, max_pairs=10, source_run_id=source["id"], generate_all_answers=True)
    drain_ai(provider, clock)
    return [(blind, source), (reference, paired)]


def test_incomplete_candidate_source_withholds_costs_and_value_in_both_arms(client, db, paired_runs, provider):
    snapshots = {}
    for evaluation, run in paired_runs:
        board = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai").json()
        assert board["candidate_cost_complete"] is True and board["cost_note"] is None
        assert len(board["rows"]) == 2
        assert all(row["cost_sample_count"] == 10 and row["sample_count"] == 10 for row in board["rows"])
        assert client.get(f"/platform/evaluations/{evaluation['id']}?method=ai").json()["best_value"] is not None
        snapshots[evaluation["id"]] = [(row["model_id"], row["score"], row["sample_count"]) for row in board["rows"]]
    source = db.get(AiRun, uuid.UUID(paired_runs[0][1]["id"]))
    source.cost_complete = False
    db.commit()
    assert db.get(AiRun, uuid.UUID(paired_runs[1][1]["id"])).cost_complete is True
    calls_before_reads = len(provider.calls)
    for evaluation, run in paired_runs:
        for selection in ("", f"&run_id={run['id']}"):
            board = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai{selection}").json()
            assert board["candidate_cost_complete"] is False
            assert board["cost_note"] and board["cost_note"] in board["description"]
            assert [(row["model_id"], row["score"], row["sample_count"]) for row in board["rows"]] == snapshots[evaluation["id"]]
            assert all(row["avg_cost_usd"] is None and row["cost_sample_count"] == 10 for row in board["rows"])
        discovery = client.get("/platform/discovery?method=ai").json()
        card = next(item for item in discovery["items"] if item["id"] == evaluation["id"])
        assert card["best_value"] is None and card["top_performing"] is not None
        assert card["top_performing"]["avg_cost_usd"] is None
        assert board["cost_note"] == card["cost_note"] and card["cost_note"] in card["recommendation_note"]
    assert len(provider.calls) == calls_before_reads


def test_reference_judge_cost_flag_does_not_replace_the_answer_source_flag(client, db, paired_runs):
    evaluation, run = paired_runs[1]
    paired = db.get(AiRun, uuid.UUID(run["id"]))
    paired.cost_complete = False
    db.commit()
    board = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai").json()
    assert board["candidate_cost_complete"] is True and board["cost_note"] is None
    assert all(row["avg_cost_usd"] is not None for row in board["rows"])
    assert client.get(f"/platform/evaluations/{evaluation['id']}?method=ai").json()["best_value"] is not None


@pytest.mark.parametrize("billing_state", [False, None, "missing"])
def test_ai_value_requires_an_explicit_complete_candidate_cost_status(billing_state):
    rows = [dict(model_id=model, score=1000, sample_count=50, cost_sample_count=50, avg_cost_usd=cost) for model, cost in (("quality", .01), ("value", .001))]
    board = {"method": "ai", "metric_label": "Elo rating", "rows": rows}
    if billing_state != "missing":
        board["candidate_cost_complete"] = billing_state
    top, value = recommendations(board)
    assert top["model_id"] == "quality" and value is None
    board["method"] = "human"
    assert recommendations(board)[1]["model_id"] == "value"


def test_candidate_billing_check_fails_closed_for_missing_or_cyclic_sources():
    db = Mock()
    paired = SimpleNamespace(id="paired", source_run_id="source", cost_complete=True)
    db.get.return_value = None
    assert _candidate_cost_complete(db, paired) is False
    db.get.return_value = paired
    assert _candidate_cost_complete(db, paired) is False

