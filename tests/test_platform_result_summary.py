"""Result state and dates come from scored evidence, never metadata edits."""
import datetime
import uuid

import pytest

from test_platform import (accept, cases, contribute, draft, drain_ai, legacy_study, provider,
                           publish, queue_run)
from test_battle_vote import vote
from test_model_submission import category, challenge, participant, submit


def board(client, evaluation, method="ai", **params):
    response = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard", params={"method": method, **params})
    assert response.status_code == 200, response.text
    return response.json()


def complete_ai(client, headers, provider, clock, *, name="Completed AI"):
    evaluation = publish(client, headers, draft(client, headers, name=name, methods=["ai"]))
    cases(client, headers, evaluation)
    run = queue_run(client, headers, evaluation)
    clock.advance(datetime.timedelta(hours=1))
    drain_ai(provider, clock)
    return evaluation, run


def ready_battle(client, headers, arena_id, worker):
    response = client.post("/arena/battles", json={"arena_challenge_id": arena_id}, headers=headers)
    assert response.status_code == 202, response.text
    worker.drain()
    return response.json()["id"]


def test_ai_result_date_is_actual_completion_and_survives_metadata_edits_and_a_new_attempt(
    client, user_headers, provider, clock,
):
    evaluation, run = complete_ai(client, user_headers, provider, clock)
    expected = dict(method="ai", status="completed", evaluated_at=clock().isoformat() + "Z",
                    date_kind="completed", has_results=True, entry_count=2, case_count=2,
                    comparison_count=2, completed_count=2, total_count=2)
    assert board(client, evaluation)["result_summary"] == expected
    clock.advance(datetime.timedelta(days=1))
    edited = client.patch(f"/platform/evaluations/{evaluation['id']}", headers=user_headers,
                          json={"description": "Updated description, same completed results."}).json()
    assert edited["result_summary"] == expected
    assert edited["updated_at"] != expected["evaluated_at"]
    queue_run(client, user_headers, evaluation)
    current = board(client, evaluation)
    assert current["run_id"] == run["id"] and current["result_summary"] == expected


def test_old_dataset_completion_does_not_complete_a_new_dataset(client, user_headers, provider, clock):
    evaluation, _ = complete_ai(client, user_headers, provider, clock)
    entry = contribute(client, user_headers, evaluation, {"id": "q3", "input": "Another question?", "reference": "A reference."})
    accept(client, user_headers, entry)
    result = board(client, evaluation)
    assert result["rows"] == []
    summary = result["result_summary"]
    assert summary["status"] == "not_started" and summary["case_count"] == 3
    assert summary["evaluated_at"] is summary["date_kind"] is None
    assert not summary["has_results"]
    assert client.get("/platform/discovery?method=ai").json()["total"] == 0


@pytest.mark.parametrize("state,expected", [("queued", "in_progress"), ("running", "in_progress"), ("failed", "failed"), ("cancelled", "cancelled")])
def test_latest_current_attempt_state_never_fabricates_a_result_date(
    client, user_headers, provider, clock, db, state, expected,
):
    from models.platform import AiRun
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation)
    stored = db.get(AiRun, uuid.UUID(run["id"]))
    stored.status = state
    stored.completed_at = clock() if state in ("failed", "cancelled") else None
    db.commit()
    summary = board(client, evaluation)["result_summary"]
    assert summary["status"] == expected and not summary["has_results"]
    assert summary["evaluated_at"] is summary["date_kind"] is None
    assert (summary["completed_count"], summary["total_count"]) == (0, 2)
    assert provider.calls == []


def test_explicit_partial_run_has_incomplete_summary_and_is_not_default_ranked_results(
    client, user_headers, provider, clock, db,
):
    from models.platform import AiRun
    evaluation, run = complete_ai(client, user_headers, provider, clock)
    stored = db.get(AiRun, uuid.UUID(run["id"]))
    stored.status = "budget_exhausted"
    stored.total_pairs = 4
    db.commit()
    current = board(client, evaluation)
    assert current["rows"] == [] and current["result_summary"]["status"] == "incomplete"
    historical = board(client, evaluation, run_id=run["id"])
    summary = historical["result_summary"]
    assert historical["run_id"] == run["id"] and summary["has_results"]
    assert summary["status"] == "incomplete" and summary["comparison_count"] == 2
    assert (summary["completed_count"], summary["total_count"]) == (2, 4)
    assert summary["evaluated_at"] == clock().isoformat() + "Z"
    assert summary["date_kind"] == "completed"
    assert client.get("/platform/discovery?method=ai").json()["total"] == 0


def test_completed_ai_recommendation_and_status_beat_newer_human_vote_in_multi_method_evaluation(
    client, user_headers, provider, clock, battle_worker, db,
):
    evaluation = legacy_study(client, user_headers, db)
    cases(client, user_headers, evaluation)
    queue_run(client, user_headers, evaluation)
    drain_ai(provider, clock)
    clock.advance(datetime.timedelta(days=1))
    battle_id = ready_battle(client, user_headers, evaluation["arena_id"], battle_worker)
    assert vote(client, user_headers, battle_id, "a").status_code == 200
    described = client.get(f"/platform/evaluations/{evaluation['id']}").json()
    assert described["top_performing"]["method"] == described["result_summary"]["method"] == "ai"
    assert described["result_summary"]["status"] == "completed"
    human = client.get(f"/platform/evaluations/{evaluation['id']}?method=human").json()
    assert human["top_performing"] is None and human["result_summary"]["method"] == "human"
    assert human["result_summary"]["status"] == "in_progress"


def test_human_voting_status_and_last_vote_are_independent_of_archive_date(
    client, user_headers, provider, clock, battle_worker,
):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["human"]))
    cases(client, user_headers, evaluation)
    assert board(client, evaluation, "human")["result_summary"]["status"] == "not_started"
    battle_id = ready_battle(client, user_headers, evaluation["arena_id"], battle_worker)
    clock.advance(datetime.timedelta(hours=2))
    assert vote(client, user_headers, battle_id, "a").status_code == 200
    last_vote = clock().isoformat() + "Z"
    summary = board(client, evaluation, "human")["result_summary"]
    assert summary["status"] == "in_progress" and summary["comparison_count"] == 1
    assert summary["date_kind"] == "last_vote" and summary["evaluated_at"] == last_vote
    clock.advance(datetime.timedelta(days=3))
    archived = client.patch(f"/platform/evaluations/{evaluation['id']}", headers=user_headers, json={"status": "archived"})
    assert archived.status_code == 200, archived.text
    summary = board(client, evaluation, "human")["result_summary"]
    assert summary["status"] == "incomplete" and summary["evaluated_at"] == last_vote
    assert summary["least_votes"] == 1 and summary["minimum_votes_per_model"] == 10
    assert client.get("/platform/discovery?method=human").json()["total"] == 0
    assert summary["date_kind"] == "last_vote"


def test_script_records_scoring_clock_and_historical_scores_keep_unknown_dates(
    client, challenge, participant, headers_for, submission_worker, clock, db,
):
    from models import Submission, Challenge
    evaluation = {"id": f"benchmark:{challenge['id']}"}
    assert board(client, evaluation, "script")["result_summary"]["status"] == "not_started"
    response = submit(client, headers_for(participant), challenge)
    assert response.status_code == 202, response.text
    assert board(client, evaluation, "script")["result_summary"]["status"] == "in_progress"
    clock.advance(datetime.timedelta(hours=2))
    assert submission_worker.drain() == 1
    summary = board(client, evaluation, "script")["result_summary"]
    assert summary["status"] == "completed" and summary["entry_count"] == 1
    assert summary["date_kind"] == "scored" and summary["evaluated_at"] == clock().isoformat() + "Z"
    stored = db.get(Submission, uuid.UUID(response.json()["id"]))
    assert stored.scored_at == clock()
    stored.scored_at = None  # An old scored row has no reliable finish date.
    stored.updated_at = clock() + datetime.timedelta(days=10)
    db.get(Challenge, uuid.UUID(challenge["id"])).updated_at = stored.updated_at
    db.commit()
    summary = board(client, evaluation, "script")["result_summary"]
    assert summary["status"] == "completed" and summary["has_results"]
    assert summary["evaluated_at"] is summary["date_kind"] is None


def test_completed_first_and_actual_finish_date_ordering_happen_before_pagination(
    client, user_headers, provider, clock, battle_worker, db,
):
    from models.platform import Evaluation
    first, _ = complete_ai(client, user_headers, provider, clock, name="First completed")
    second, _ = complete_ai(client, user_headers, provider, clock, name="Second completed")
    # Creation/metadata times intentionally conflict with finish order.
    db.get(Evaluation, uuid.UUID(first["id"])).created_at = clock() + datetime.timedelta(days=100)
    db.commit()
    clock.advance(datetime.timedelta(days=1))
    human = publish(client, user_headers, draft(client, user_headers, name="New human vote", methods=["human"]))
    cases(client, user_headers, human)
    battle_id = ready_battle(client, user_headers, human["arena_id"], battle_worker)
    assert vote(client, user_headers, battle_id, "a").status_code == 200
    expected = [second["id"], first["id"], human["id"]]
    for path, ids in (("/platform/evaluations", expected), ("/platform/discovery", expected[:2])):
        assert client.get(path).json()["total"] == len(ids)
        assert [client.get(path, params={"limit": 1, "offset": offset}).json()["items"][0]["id"] for offset in range(len(ids))] == ids
    assert [item["id"] for item in client.get("/platform/evaluations?method=human").json()["items"]] == [human["id"]]


def test_rankings_per_method_and_unranked_evaluations_split_and_page_the_whole_list(
    client, user_headers, provider, clock, battle_worker, db,
):
    both = legacy_study(client, user_headers, db, name="Both methods")
    cases(client, user_headers, both)
    queue_run(client, user_headers, both)
    clock.advance(datetime.timedelta(hours=1))
    drain_ai(provider, clock)
    only_ai, _ = complete_ai(client, user_headers, provider, clock, name="AI only")
    clock.advance(datetime.timedelta(days=1))
    battle_id = ready_battle(client, user_headers, both["arena_id"], battle_worker)
    assert vote(client, user_headers, battle_id, "a").status_code == 200
    waiting = publish(client, user_headers, draft(client, user_headers, name="No results yet"))
    path = "/platform/evaluations"

    def listed(**params):
        answer = client.get(path, params=params).json()
        return [(item["id"], item["top_performing"] and item["top_performing"]["method"]) for item in answer["items"]], answer["total"]

    # A single human vote is reviewable but cannot produce a recommendation.
    rankings = [(only_ai["id"], "ai"), (both["id"], "ai")]
    assert listed(ranked_only=True, per_method=True) == (rankings, 2)
    assert [listed(ranked_only=True, per_method=True, limit=1, offset=i) for i in (0, 1)] == [(rankings[:1], 2), (rankings[1:], 2)]
    assert listed(ranked_only=True, per_method=True, method="human") == ([], 0)
    # An evaluation with any ranking is not among the others, unless the
    # chosen method has none.
    assert listed(unranked_only=True) == ([(waiting["id"], None)], 1)
    assert {id for id, _ in listed(unranked_only=True, method="human")[0]} == {waiting["id"], both["id"]}
    # Each entry carries its own method's results, never another's.
    for item in client.get(path, params={"per_method": True, "ranked_only": True}).json()["items"]:
        assert item["result_summary"]["method"] == item["ranking_preview"]["method"] == item["top_performing"]["method"]


def test_results_hidden_from_a_viewer_are_listed_as_unranked(client, user_headers, provider, clock, db):
    from models.platform import Evaluation
    evaluation, _ = complete_ai(client, user_headers, provider, clock)
    db.get(Evaluation, uuid.UUID(evaluation["id"])).result_visibility = "team"
    db.commit()
    path = "/platform/evaluations"
    assert client.get(path, params={"ranked_only": True, "per_method": True}).json()["total"] == 0
    other = client.get(path, params={"unranked_only": True}).json()
    assert [item["id"] for item in other["items"]] == [evaluation["id"]]
    assert other["items"][0]["can_view_results"] is False and other["items"][0]["result_summary"] is None


def test_hidden_result_summary_does_not_expose_state_or_dates(client, user_headers, provider, db, make_user):
    from models.platform import Evaluation
    from service.platform_catalogue import describe
    evaluation = draft(client, user_headers, participant_access="team", result_visibility="team")
    stored = db.get(Evaluation, uuid.UUID(evaluation["id"]))
    outsider = make_user(name="summary-outsider")
    for viewer in (None, outsider):
        item = describe(db, stored, viewer)
        assert item["can_view_results"] is False
        assert item["result_summary"] is item["top_performing"] is None


def test_utc_serializer_converts_aware_dates_without_local_time_ambiguity():
    from service.platform_catalogue import _utc_iso
    india = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    assert _utc_iso(datetime.datetime(2026, 12, 15, 5, 14, 20, tzinfo=india)) == "2026-12-14T23:44:20Z"


@pytest.mark.parametrize("votes, eligible", [(9, False), (10, True)])
def test_human_vote_floor_counts_each_configuration_and_unseen_participants(votes, eligible):
    from service.platform_catalogue import _human_coverage, recommendations
    rows = [dict(model_id="same", configuration_id=key, sample_count=count, score=1000)
            for key, count in [("raw", 20), ("skilled", votes)]]
    assert _human_coverage(rows, ["raw", "skilled", "unseen"])["least_votes"] == 0
    summary = _human_coverage(rows, ["raw", "skilled"])
    assert summary["entry_count"] == 2 and summary["least_votes"] == votes
    top, _ = recommendations(dict(method="human", rows=rows, result_summary=summary, metric_label="Elo"))
    assert (top is not None) is eligible


def test_voted_lists_only_the_evaluations_this_person_has_voted_in(
    client, user_headers, make_user, headers_for, battle_worker, provider,
):
    voted_in = publish(client, user_headers, draft(client, user_headers, name="Voted in", methods=["human"]))
    untouched = publish(client, user_headers, draft(client, user_headers, name="Not voted in", methods=["human"]))
    for evaluation in (voted_in, untouched):
        cases(client, user_headers, evaluation)
    battle_id = ready_battle(client, user_headers, voted_in["arena_id"], battle_worker)
    assert vote(client, user_headers, battle_id, "a").status_code == 200
    # A Battle shown but not voted on does not count.
    ready_battle(client, user_headers, untouched["arena_id"], battle_worker)
    mine = client.get("/platform/evaluations", params={"method": "human", "voted": True}, headers=user_headers).json()
    assert [item["name"] for item in mine["items"]] == ["Voted in"] and mine["total"] == 1
    other = headers_for(make_user("user", "someone-else"))
    assert client.get("/platform/evaluations", params={"voted": True}, headers=other).json()["total"] == 0
    assert client.get("/platform/evaluations", params={"voted": True}).status_code == 401
