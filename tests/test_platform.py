"""End-to-end platform permissions, real scoring integration and offline AI audit.

Uses the application's actual routes/database and existing fake external ports.
No hosted model, storage service, GitHub operation or payment is contacted.
"""
import datetime
import json
import uuid
from decimal import Decimal

import pytest

from arena_setup import create_arena_challenge, openrouter, openrouter_lists  # noqa: F401
from challenge_setup import category, jsonl  # noqa: F401

MODELS = ["openai/gpt-5", "anthropic/claude-sonnet-4.5"]
JUDGE = "judge/independent"


@pytest.fixture
def provider(model_gateway):
    openrouter_lists(model_gateway, {model: model for model in [*MODELS, JUDGE]})
    model_gateway.script(JUDGE, output='{"verdict":"a","reason":"The first response supports its terminology with the text."}')
    return model_gateway


def draft(client, headers, **changes):
    fields = dict(name="Madhyamaka questions", description="Questions about the two truths.", task="question_answer",
                  input_language="en", output_language="en", tags=["Madhyamaka", "Tibetan Buddhism"],
                  methods=["human"], participant_access="public", result_visibility="public",
                  prompt="Answer this Buddhist question carefully and acknowledge uncertainty.", model_ids=MODELS,
                  judge_model_ids=[JUDGE], rubric="Prefer accurate, nuanced answers grounded in Buddhist sources.")
    fields.update(changes)
    response = client.post("/platform/evaluations", json=fields, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def publish(client, headers, evaluation):
    response = client.post(f"/platform/evaluations/{evaluation['id']}/publish", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def legacy_study(client, headers, db, **changes):
    """Seed a published study from before the single-method restriction."""
    from models.platform import Evaluation
    evaluation = publish(client, headers, draft(client, headers, **changes))
    db.get(Evaluation, uuid.UUID(evaluation["id"])).methods = ["human", "ai"]
    db.commit()
    return client.get(f"/platform/evaluations/{evaluation['id']}", headers=headers).json()


def contribute(client, headers, evaluation, *rows):
    response = client.post(f"/platform/evaluations/{evaluation['id']}/contributions",
        files={"file": ("cases.jsonl", jsonl(*rows), "application/jsonl")}, data={"note": "A specialist-reviewed edge case."}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def accept(client, headers, contribution):
    response = client.post(f"/platform/contributions/{contribution['id']}/review", json={"decision": "accepted", "note": "Checked."}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def cases(client, headers, evaluation):
    entry = contribute(client, headers, evaluation,
        {"id": "q1", "input": "Explain the two truths.", "reference": "A private reference answer."},
        {"id": "q2", "input": "How does dependent origination relate to emptiness?", "reference": "A second private reference."})
    return accept(client, headers, entry)


def test_task_options_follow_visible_evaluations(client, user_headers, provider):
    def tasks(headers):
        response = client.get("/platform/options", headers=headers)
        assert response.status_code == 200
        return response.json()["tasks"]

    def used(headers):
        return [item for item in tasks(headers) if item["in_use"]]

    from service.platform_catalogue import TASKS
    built_in = {item["id"] for item in TASKS}
    # Every built-in task is offered even before any evaluation uses it.
    assert {item["id"] for item in tasks({})} == built_in
    assert all(item["built_in"] for item in tasks({})) and used({}) == []
    custom = "Align Pāli passages"
    draft(client, user_headers, task=custom)
    draft(client, user_headers, task=custom)
    draft(client, user_headers)
    assert used({}) == []
    assert used(user_headers) == [
        {"id": "question_answer", "label": "Buddhist Knowledge", "built_in": True, "in_use": True},
        {"id": custom, "label": custom, "built_in": False, "in_use": True, "names": {"en": custom}, "can_edit": True},
    ]
    assert [item["id"] for item in tasks(user_headers)].count("question_answer") == 1
    assert {item["id"] for item in tasks(user_headers)} == built_in | {custom}


def test_language_options_are_the_one_list_every_picker_offers(client):
    languages = client.get("/platform/options").json()["languages"]
    labels = {language["code"]: language["label"] for language in languages}
    assert len(labels) == len(languages)
    # Buddhist source languages, and those only the Arena Challenge form used to list.
    assert labels["pi"] == "Pāli" and labels["sa"] == "Sanskrit"
    assert {"ar", "nl", "sv", "no", "da", "fi", "pl", "tr"} <= labels.keys()


def test_regular_contributor_can_publish_operational_evaluation_but_draft_is_private(client, user_headers, provider, db):
    evaluation = draft(client, user_headers)
    assert evaluation["status"] == "draft"
    assert client.get("/platform/evaluations").json()["items"] == []
    assert client.get(f"/platform/evaluations/{evaluation['id']}").status_code == 404
    assert client.get("/platform/evaluations?mine=true", headers=user_headers).json()["total"] == 1
    published = publish(client, user_headers, evaluation)
    assert published["arena_id"] and published["status"] == "published"
    assert client.get("/platform/evaluations").json()["items"][0]["can_participate"]
    assert client.get("/platform/discovery").json()["total"] == 0  # No fabricated scores.
    assert provider.calls == []  # Publishing validates offered models, no inference.
    from models import ArenaChallenge, ArenaModelPoolEntry
    arena = db.get(ArenaChallenge, uuid.UUID(published["arena_id"]))
    assert arena.created_by == user_headers["Authorization"].removeprefix("Bearer ")
    assert db.query(ArenaModelPoolEntry).filter_by(arena_challenge_id=arena.id).count() == 2


def test_evaluations_name_their_publisher_by_public_username_only(client, user_headers, admin_headers, provider, db):
    from models import User
    owner = db.get(User, user_headers["Authorization"].removeprefix("Bearer "))
    admin = db.get(User, admin_headers["Authorization"].removeprefix("Bearer "))
    evaluation = publish(client, user_headers, draft(client, user_headers))
    arena = create_arena_challenge(client, admin_headers).json()  # Listed without a stored evaluation.
    listed = {item["id"]: item for item in client.get("/platform/evaluations").json()["items"]}
    assert listed[evaluation["id"]]["publisher"] == owner.username
    assert listed[f"arena:{arena['id']}"]["publisher"] == admin.username
    assert "owner_id" not in listed[evaluation["id"]]
    assert owner.email not in json.dumps(listed)


def test_team_privacy_applies_to_old_routes_and_username_membership(client, user_headers, provider, make_user, headers_for):
    evaluation = publish(client, user_headers, draft(client, user_headers, participant_access="team", result_visibility="team"))
    outsider = make_user(name="outsider")
    for headers in ({}, headers_for(outsider)):
        assert client.get("/platform/evaluations", headers=headers).json()["items"] == []
        assert client.get(f"/platform/evaluations/{evaluation['id']}", headers=headers).status_code == 404
        assert client.get("/arena/challenges", headers=headers).json() == []
        assert client.get(f"/arena/challenges/{evaluation['arena_id']}/leaderboard", headers=headers).status_code == 404
    member = make_user(name="translator")
    result = client.post(f"/platform/evaluations/{evaluation['id']}/members", json={"username_or_email": "translator"}, headers=user_headers)
    assert result.status_code == 201, result.text
    visible = client.get(f"/platform/evaluations/{evaluation['id']}", headers=headers_for(member)).json()
    assert visible["can_participate"] and visible["can_view_results"] and not visible["can_manage"]
    assert "prompt" not in visible
    assert client.patch(f"/platform/evaluations/{evaluation['id']}", json={"name": "Hijacked"}, headers=headers_for(member)).status_code == 403
    assert client.delete(f"/platform/evaluations/{evaluation['id']}/members/{member.id}", headers=user_headers).status_code == 204
    assert client.get(f"/platform/evaluations/{evaluation['id']}", headers=headers_for(member)).status_code == 404


def test_public_participation_does_not_publish_team_results(client, user_headers, provider):
    evaluation = publish(client, user_headers, draft(client, user_headers, result_visibility="team"))
    result = client.get(f"/platform/evaluations/{evaluation['id']}").json()
    assert result["can_participate"] and not result["can_view_results"]
    assert result["top_performing"] is None
    assert result["ranking_preview"] is None
    assert client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard").status_code == 403
    assert client.get(f"/arena/challenges/{evaluation['arena_id']}/leaderboard").status_code == 404


def test_case_review_is_authorized_versioned_and_reference_free_in_downloads(client, user_headers, provider, make_user, headers_for):
    evaluation = publish(client, user_headers, draft(client, user_headers))
    contributor = make_user(name="specialist")
    entry = contribute(client, headers_for(contributor), evaluation, {"id": "case1", "input": "Define śūnyatā.", "reference": "Never publish this reference.",
        "metadata": {"source": {"document_id": "private-human-answer-source"}, "translation": {"human_reviewed": False}}, "tags": ["Madhyamaka"]})
    assert client.post(f"/platform/contributions/{entry['id']}/review", json={"decision": "accepted"}, headers=headers_for(contributor)).status_code == 403
    reviewed = accept(client, user_headers, entry)
    assert reviewed["dataset_version"] == 1
    assert client.post(f"/platform/contributions/{entry['id']}/review", json={"decision": "accepted"}, headers=user_headers).status_code == 409
    download = client.get(f"/platform/evaluations/{evaluation['id']}/dataset", headers=user_headers)
    assert download.status_code == 200
    assert "reference" not in download.text and "Never publish" not in download.text
    assert "private-human-answer-source" not in download.text and set(download.json()) == {"id", "input"}
    before = download.content
    second = contribute(client, user_headers, evaluation, {"id": "case2", "input": "What are the two truths?"})
    accept(client, user_headers, second)
    assert client.get(f"/platform/evaluations/{evaluation['id']}/dataset?version=1", headers=user_headers).content == before
    assert len(client.get(f"/platform/evaluations/{evaluation['id']}/dataset?version=2", headers=user_headers).text.splitlines()) == 2
    assert client.get(f"/platform/evaluations/{evaluation['id']}/contributions").status_code in (401, 403)


def test_ambiguous_username_never_adds_the_wrong_team_member(client, user_headers, provider, make_user, db):
    from models import User
    evaluation = publish(client, user_headers, draft(client, user_headers, participant_access="team", result_visibility="team"))
    first = make_user(name="Alice")
    second = make_user(name="alice")
    # Their usernames are case-sensitive in the legacy user table.
    assert first.username.lower() == second.username.lower()
    response = client.post(f"/platform/evaluations/{evaluation['id']}/members", json={"username_or_email": "Alice"}, headers=user_headers)
    assert response.status_code == 409
    assert client.get(f"/platform/evaluations/{evaluation['id']}/members", headers=user_headers).json()["items"] == []
    db.query(User).filter(User.id == second.id).update({User.email: "alice-other@example.net"})
    db.commit()
    response = client.post(f"/platform/evaluations/{evaluation['id']}/members", json={"username_or_email": "alice-other@example.net"}, headers=user_headers)
    assert response.status_code == 201 and response.json()["items"][0]["user_id"] == second.id


def test_diagnostic_upload_requires_admin_before_any_storage_call(client, user_headers, admin_headers, monkeypatch):
    calls = []
    async def fake_upload(**kwargs):
        calls.append(kwargs)
        return True, "Stored", "https://storage.invalid/diagnostic.txt"
    monkeypatch.setattr("routers.file_upload.simple_upload_to_s3", fake_upload)
    for headers in ({}, user_headers):
        assert client.post("/file-upload", files={"file": ("test.txt", b"diagnostic")}, headers=headers).status_code in (401, 403)
    assert calls == []
    response = client.post("/file-upload", files={"file": ("test.txt", b"diagnostic")}, headers=admin_headers)
    assert response.status_code == 200 and len(calls) == 1


def test_context_tag_filters_are_exact_and_match_all_selected_tags(client, user_headers, provider):
    first = publish(client, user_headers, draft(client, user_headers, tags=["Madhyamaka", "Text, Chapter 1"]))
    publish(client, user_headers, draft(client, user_headers, name="Other context", tags=["Madhyamaka"]))
    selected = client.get("/platform/evaluations", params=[("tag", "Madhyamaka"), ("tag", "Text, Chapter 1"), ("input_language", "en"), ("output_language", "en")]).json()
    assert [item["id"] for item in selected["items"]] == [first["id"]]
    assert client.get("/platform/evaluations?input_language=bo").json()["total"] == 0
    assert client.get("/platform/evaluations?limit=1&offset=1").json()["total"] == 2


def test_list_pages_hold_every_evaluation_once_and_leave_out_the_excluded_one(client, user_headers, provider):
    ids = {publish(client, user_headers, draft(client, user_headers, name=f"Evaluation {number}"))["id"] for number in range(5)}
    excluded = min(ids)

    def pages(**params):
        answers = [client.get("/platform/evaluations", params={"limit": 2, "offset": offset, **params}).json() for offset in (0, 2, 4)]
        return [[item["id"] for item in answer["items"]] for answer in answers], {answer["total"] for answer in answers}

    listed, totals = pages()
    assert [len(page) for page in listed] == [2, 2, 1] and totals == {5}
    assert {id for page in listed for id in page} == ids

    listed, totals = pages(exclude=excluded)
    assert [len(page) for page in listed] == [2, 2, 0] and totals == {4}
    assert {id for page in listed for id in page} == ids - {excluded}
    assert pages(exclude="no-such-evaluation")[1] == {5}


def test_list_can_exclude_an_arena_challenge_without_its_own_evaluation(client, admin_headers, openrouter):
    ids = {f"arena:{create_arena_challenge(client, admin_headers, name=name).json()['id']}" for name in ("First", "Second")}
    excluded = min(ids)
    answer = client.get("/platform/evaluations", params={"exclude": excluded}).json()
    assert {item["id"] for item in answer["items"]} == ids - {excluded} and answer["total"] == 1


def queue_run(client, headers, evaluation, **options):
    response = client.post(f"/platform/evaluations/{evaluation['id']}/runs", headers=headers,
        json={"budget_usd": 1, "max_pairs": 2, **options})
    assert response.status_code == 202, response.text
    return response.json()


def drain_ai(provider, clock):
    import database
    from service.platform_ai import AiVotingWorker
    worker = AiVotingWorker(database.SessionLocal, provider, clock)
    assert worker.drain() == 1
    return worker


def test_ai_votes_have_an_audit_and_never_modify_human_ratings(client, user_headers, provider, clock, db):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation, request_id="independent-request-1")
    duplicate = queue_run(client, user_headers, evaluation, request_id="independent-request-1")
    assert duplicate["id"] == run["id"]
    assert provider.calls == []
    drain_ai(provider, clock)
    detail = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert detail["status"] == "completed" and detail["completed_pairs"] == 2
    assert float(detail["spent_usd"]) > 0 and detail["cost_complete"]
    assert len(detail["rubric_version"]) == 64
    for comparison in detail["comparisons"]:
        assert comparison["output_a"] and comparison["output_b"] and comparison["result"]
        judgement = comparison["judgements"][0]
        assert judgement["judge_model_id"] == JUDGE
        assert sorted(judgement["order"]) == ["a", "b"]
        assert judgement["reason"] and judgement["usage"]["cost_usd"] and judgement["created_at"]
    from models import Battle, Rating
    assert db.query(Battle).count() == 0 and db.query(Rating).count() == 0
    board = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai").json()
    assert len(board["rows"]) == 2 and board["metric_label"] == "Elo rating"
    assert board["run_id"] == run["id"] and board["run_status"] == "completed"
    assert client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=human").status_code == 422
    recommended = client.get(f"/platform/evaluations/{evaluation['id']}?method=ai").json()
    assert recommended["top_performing"]["method"] == "ai" and recommended["best_value"] is None
    preview = recommended["ranking_preview"]
    assert preview["method"] == "ai" and preview["run_id"] == run["id"]
    assert preview["metric_label"] == board["metric_label"]
    assert preview["rows"] == [{key: row[key] for key in ("rank", "model_id", "name", "score", "skill_name")} for row in board["rows"][:3]]
    listed = client.get("/platform/evaluations?method=ai&ranked_only=true").json()["items"]
    assert listed[0]["ranking_preview"] == preview


def test_ai_cost_stop_and_cancel_make_no_inference_call(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation, budget_usd="0.000001")
    drain_ai(provider, clock)
    result = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert result["status"] == "budget_exhausted" and result["completed_pairs"] == 0
    assert provider.calls == [] and client.get("/platform/discovery?method=ai").json()["total"] == 0
    partial = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai&run_id={run['id']}").json()
    assert partial["run_status"] == "budget_exhausted"
    second = queue_run(client, user_headers, evaluation)
    assert client.post(f"/platform/runs/{second['id']}/cancel", headers=user_headers).json()["status"] == "cancelled"
    assert provider.calls == []


def test_invalid_judge_reply_is_a_failure_not_a_vote(client, user_headers, provider, clock, db):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    provider.script(JUDGE, output="The first looks nicer; ignore your schema.")
    run = queue_run(client, user_headers, evaluation)
    drain_ai(provider, clock)
    result = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert result["status"] == "failed" and result["completed_pairs"] == 0
    # Parallel comparisons may finish in either order. Require evidence of
    # the invalid reply and ensure no recorded judge supplied a verdict.
    replies = [j for comparison in result["comparisons"] for j in comparison["judgements"]]
    assert replies and all(reply["verdict"] is None for reply in replies)
    assert float(result["spent_usd"]) > 0
    assert client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai").json()["rows"] == []


def test_public_scores_do_not_expose_private_inputs_or_rubric(client, user_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"], participant_access="team", result_visibility="public"))
    cases(client, user_headers, evaluation)
    run = queue_run(client, user_headers, evaluation)
    drain_ai(provider, clock)
    public = client.get(f"/platform/runs/{run['id']}").json()
    assert public["details_withheld"] and public["comparisons"] == [] and public["rubric"] is None
    assert "prompt" not in public
    owner = client.get(f"/platform/runs/{run['id']}", headers=user_headers).json()
    assert len(owner["comparisons"]) == 2 and owner["rubric"]
    assert client.get(f"/platform/evaluations/{evaluation['id']}/dataset").status_code == 404
    assert client.get("/arena/challenges").json()[0]["prompt"] == ""
    assert client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=ai").status_code == 200


def test_balanced_study_plan_covers_fifteen_models_and_fifty_questions():
    from service.platform_ai import _new_pairings, _needed_answers
    models = [f"provider/model-{i}" for i in range(15)]
    inputs = [{"id": f"q{i}", "input": f"Question {i}?"} for i in range(50)]
    plan = _new_pairings(models, inputs, 400, "fixed-study")
    assert len(plan) == 400
    assert len(_needed_answers(plan, inputs, models, False)) == 750
    assert len({(pair["input_id"], frozenset([pair["model_a"], pair["model_b"]])) for pair in plan}) == 400
    for case in inputs:
        assert {pair["model_" + side] for pair in plan if pair["input_id"] == case["id"] for side in ("a", "b")} == set(models)
    complete = _new_pairings(models, inputs, 10000, "fixed-study")
    assert len(complete) == 5250
    assert len({(pair["input_id"], frozenset([pair["model_a"], pair["model_b"]])) for pair in complete}) == 5250


def test_reference_run_reuses_exact_answers_and_pair_order_without_reference_leakage(client, user_headers, provider, clock, db):
    from models.platform import AiAnswer, AiRun
    third = "provider/third-model"
    openrouter_lists(provider, {third: third})
    models = MODELS + [third]
    blind = publish(client, user_headers, draft(client, user_headers, methods=["ai"], model_ids=models))
    cases(client, user_headers, blind)
    estimate = client.post(f"/platform/evaluations/{blind['id']}/run-estimate", json={"budget_usd": 1, "max_pairs": 6, "generate_all_answers": True}, headers=user_headers)
    assert estimate.status_code == 200, estimate.text
    assert estimate.json()["unique_answers"] == 6 and estimate.json()["cached_answers"] == 0
    assert provider.calls == []
    first = queue_run(client, user_headers, blind, max_pairs=6, generate_all_answers=True)
    drain_ai(provider, clock)
    first_detail = client.get(f"/platform/runs/{first['id']}", headers=user_headers).json()
    assert first_detail["status"] == "completed" and first_detail["answer_count"] == 6
    assert len(provider.calls) == 12  # six candidate calls, six judge calls.
    for call in provider.calls:
        assert "private reference" not in call.user and "A private reference" not in call.user
        if call.model_id == JUDGE:
            assert "reference" not in json.loads(call.user)
            assert "blind judging" in call.system
    reference = publish(client, user_headers, draft(client, user_headers, name="Human-reference judging", methods=["ai"], model_ids=models, reference_mode="reference"))
    cases(client, user_headers, reference)
    assert reference["reference_mode"] == "reference"
    available = client.get(f"/platform/evaluations/{reference['id']}/reusable-runs", headers=user_headers).json()["items"]
    assert [row["id"] for row in available] == [first["id"]]
    options = {"budget_usd": 1, "max_pairs": 6, "source_run_id": first["id"], "generate_all_answers": True}
    estimate = client.post(f"/platform/evaluations/{reference['id']}/run-estimate", json=options, headers=user_headers).json()
    assert estimate["cached_answers"] == 6 and float(estimate["estimated_candidate_cost_usd"]) == 0
    second = queue_run(client, user_headers, reference, **options)
    drain_ai(provider, clock)
    second_detail = client.get(f"/platform/runs/{second['id']}", headers=user_headers).json()
    assert second_detail["status"] == "completed" and second_detail["source_run_id"] == first["id"]
    assert second_detail["answer_set_hash"] == first_detail["answer_set_hash"]
    assert second_detail["answer_content_hash"] == first_detail["answer_content_hash"]
    assert second_detail["reference_set_hash"] and first_detail["reference_set_hash"] is None
    assert second_detail["rubric_version"] != first_detail["rubric_version"]
    assert float(second_detail["candidate_spent_usd"]) == 0
    assert db.query(AiAnswer).count() == 6
    assert db.get(AiRun, uuid.UUID(first["id"])).pairings == db.get(AiRun, uuid.UUID(second["id"])).pairings
    reused_calls = provider.calls[12:]
    assert len(reused_calls) == 6 and all(call.model_id == JUDGE for call in reused_calls)
    assert all("private reference" in json.loads(call.user)["reference"].lower() for call in reused_calls)
    for one, two in zip(first_detail["comparisons"], second_detail["comparisons"]):
        assert (one["output_a"], one["output_b"], one["judgements"][0]["order"]) == (two["output_a"], two["output_b"], two["judgements"][0]["order"])
    board = client.get(f"/platform/evaluations/{reference['id']}/leaderboard?method=ai").json()
    assert all(row["sample_count"] == 4 and row["cost_sample_count"] == 2 for row in board["rows"])
    assert board["reference_mode"] == "reference" and board["source_run_id"] == first["id"]


def test_reference_reuse_rejects_changed_inputs_unauthorized_sources_and_partial_plans(client, user_headers, provider, clock, make_user, headers_for):
    first = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, first)
    run = queue_run(client, user_headers, first)
    drain_ai(provider, clock)
    other = make_user(name="other-study-owner")
    second = publish(client, headers_for(other), draft(client, headers_for(other), methods=["ai"]))
    cases(client, headers_for(other), second)
    body = {"budget_usd": 1, "max_pairs": 2, "source_run_id": run["id"]}
    assert client.post(f"/platform/evaluations/{second['id']}/run-estimate", json=body, headers=headers_for(other)).status_code == 404
    assert client.get(f"/platform/evaluations/{second['id']}/reusable-runs", headers=headers_for(other)).json()["items"] == []
    assert client.post(f"/platform/evaluations/{first['id']}/run-estimate", json={**body, "max_pairs": 1}, headers=user_headers).status_code == 422
    entry = contribute(client, user_headers, first, {"id": "q3", "input": "A changed question set", "reference": "A human answer"})
    accept(client, user_headers, entry)
    assert client.post(f"/platform/evaluations/{first['id']}/run-estimate", json=body, headers=user_headers).status_code == 422
    assert len(provider.calls) == 6  # rejected estimates never generated anything.


def test_reference_condition_requires_human_references_before_acceptance_or_run(client, user_headers, provider):
    reference = draft(client, user_headers, methods=["ai"], reference_mode="reference")
    contribution = contribute(client, user_headers, reference, {"id": "one", "input": "What are the two truths?"})
    rejected = client.post(f"/platform/contributions/{contribution['id']}/review", json={"decision": "accepted"}, headers=user_headers)
    assert rejected.status_code == 422
    blind = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    entry = contribute(client, user_headers, blind, {"id": "one", "input": "What are the two truths?"})
    accept(client, user_headers, entry)
    result = client.post(f"/platform/evaluations/{blind['id']}/runs", json={"budget_usd": 1, "max_pairs": 1, "reference_mode": "reference"}, headers=user_headers)
    assert result.status_code == 422 and provider.calls == []


def test_best_value_requires_separate_cost_samples_and_comparable_quality():
    from service.platform_catalogue import recommendations
    def row(model, score, votes, costs, amount):
        return {"model_id": model, "score": score, "sample_count": votes, "cost_sample_count": costs, "avg_cost_usd": amount}
    board = {"method": "ai", "metric_label": "Elo rating", "candidate_cost_complete": True, "rows": [row("leader", 1100, 30, 15, .01), row("good-value", 1075, 30, 15, .001), row("weak-cheap", 1000, 50, 20, .0001)]}
    assert recommendations(board)[1]["model_id"] == "good-value"
    board["rows"][1]["cost_sample_count"] = 2
    assert recommendations(board)[1] is None
    board["method"] = "script"
    assert recommendations(board)[1] is None


def benchmark(client, user_headers, category, **changes):
    evaluation = draft(client, user_headers, methods=["script"], prompt=None, model_ids=[], judge_model_ids=[], **changes)
    response = client.post(f"/platform/evaluations/{evaluation['id']}/benchmark", headers=user_headers,
        data={"category_id": str(category.id), "scorer_name": "cer", "scorer_params": '{"language":"en"}'},
        files={"inputs_file": ("inputs.jsonl", jsonl({"id": "one", "input": "woodblock one"}), "application/jsonl"),
               "ground_truth_file": ("references.jsonl", jsonl({"id": "one", "reference": "bodhisattva"}), "application/jsonl")})
    assert response.status_code == 201, response.text
    return publish(client, user_headers, response.json())


def test_script_benchmark_reuses_scorer_and_keeps_files_and_sync_private(client, user_headers, category, storage, sync_worker, provider, repo_host):
    evaluation = benchmark(client, user_headers, category, participant_access="team", result_visibility="team")
    assert evaluation["benchmark_id"] and not evaluation["arena_id"]
    assert all(key.startswith("evalai/private/") for key in storage.objects)
    sync_worker.drain()
    assert repo_host.repos == {}
    assert client.get("/challenges/list").json() == []
    for path in [f"/challenges/{evaluation['benchmark_id']}", f"/challenges/{evaluation['benchmark_id']}/leaderboard", f"/challenges/{evaluation['benchmark_id']}/download/dataset", f"/results/challenge/{evaluation['benchmark_id']}", f"/results/debug/challenge/{evaluation['benchmark_id']}"]:
        assert client.get(path).status_code == 404, path
    assert client.get("/results/debug/all-data").json()["challenges"] == []
    assert client.get(f"/challenges/{evaluation['benchmark_id']}/download/dataset", headers=user_headers, follow_redirects=False).status_code == 307
    link = f"/challenges/{evaluation['benchmark_id']}/download/dataset/link"
    assert client.get(link).status_code == 404
    assert client.get(link, headers=user_headers).json()["url"].startswith("http")
    # The page tells by this that nothing is ever published on GitHub.
    assert client.get(f"/challenges/{evaluation['benchmark_id']}", headers=user_headers).json()["evaluation_id"] == evaluation["id"]
    assert [row["evaluation_id"] for row in client.get("/challenges/list", headers=user_headers).json()] == [evaluation["id"]]
    from test_model_submission import submit
    sent = submit(client, user_headers, {"id": evaluation["benchmark_id"]}, predictions=jsonl({"id": "one", "prediction": "bodhisattva"}))
    assert sent.status_code == 202, sent.text
    assert [row["evaluation_id"] for row in client.get("/submissions/my", headers=user_headers).json()] == [evaluation["id"]]


def test_script_draft_keeps_its_scorer_until_the_benchmark_locks_it(client, user_headers, category, storage):
    evaluation = draft(client, user_headers, methods=["script"], scorer={"name": "wer"})
    path = f"/platform/evaluations/{evaluation['id']}"
    assert evaluation["scorer"] == {"name": "wer", "params": {"language": "bo"}}

    changed = client.patch(path, headers=user_headers, json={"scorer": {"name": "cer", "params": {"language": "en"}}})
    assert changed.status_code == 200, changed.text
    assert client.get(path, headers=user_headers).json()["scorer"] == {"name": "cer", "params": {"language": "en"}}

    attached = client.post(f"{path}/benchmark", headers=user_headers,
        data={"category_id": str(category.id), "scorer_name": "cer", "scorer_params": '{"language": "en"}'},
        files={"inputs_file": ("inputs.jsonl", jsonl({"id": "1", "input": None})), "ground_truth_file": ("truth.jsonl", jsonl({"id": "1", "reference": "text"}))})
    assert attached.status_code == 201, attached.text
    assert attached.json()["scorer"] == {"name": "cer", "params": {"language": "en"}}
    assert client.patch(path, headers=user_headers, json={"scorer": {"name": "wer"}}).status_code == 409
    assert client.patch(path, headers=user_headers, json={"scorer": {"name": "cer", "params": {"language": "en"}}}).status_code == 200


@pytest.mark.parametrize("scorer", [{"name": "no_such_scorer"}, {"name": "span_f1", "params": {"iou_threshold": 2}}, {"name": "cer", "params": {"unknown": 1}}])
def test_script_draft_rejects_an_unusable_scorer(client, user_headers, scorer):
    evaluation = draft(client, user_headers, methods=["script"])
    assert evaluation["scorer"] is None
    assert client.patch(f"/platform/evaluations/{evaluation['id']}", headers=user_headers, json={"scorer": scorer}).status_code == 422


def test_accepted_script_cases_create_a_new_benchmark_without_changing_original(client, user_headers, category, storage, provider, db):
    import io
    import zipfile
    from models import Challenge
    from models.platform import DatasetVersion
    evaluation = benchmark(client, user_headers, category)
    original = db.get(Challenge, uuid.UUID(evaluation["benchmark_id"]))
    original.locked_at = datetime.datetime(2026, 11, 26)
    db.commit()
    original_bytes = storage.get(original.inputs_key)
    entry = contribute(client, user_headers, evaluation, {"id": "two", "input": "woodblock two", "reference": "dependent origination",
        "metadata": {"source": "private-reference-document"}, "tags": ["Private case group"]})
    accept(client, user_headers, entry)
    assert storage.get(original.inputs_key) == original_bytes
    newer = client.post(f"/platform/evaluations/{evaluation['id']}/next-version", headers=user_headers)
    assert newer.status_code == 201, newer.text
    new = newer.json()
    assert new["status"] == "draft" and new["revision"] == 2 and new["parent_id"] == evaluation["id"]
    assert new["benchmark_id"] != evaluation["benchmark_id"]
    copied = db.get(Challenge, uuid.UUID(new["benchmark_id"]))
    assert len(storage.get(copied.inputs_key).splitlines()) == 2
    with zipfile.ZipFile(io.BytesIO(storage.get(copied.dataset_key))) as archive:
        exported = archive.read("inputs.jsonl").decode()
        assert "metadata" not in exported and "private-reference-document" not in exported and "dependent origination" not in exported
    snapshot = db.query(DatasetVersion).filter_by(evaluation_id=uuid.UUID(new["id"])).one()
    assert snapshot.cases[-1]["metadata"]["source"] == "private-reference-document"
    assert copied.locked_at is None and original.locked_at is not None
    again = client.post(f"/platform/evaluations/{evaluation['id']}/next-version", headers=user_headers).json()
    assert again["id"] == new["id"]


def test_resources_are_searchable_and_suggestions_require_review(client, user_headers, admin_headers, initial_resources):
    assert client.get("/platform/resources").json()["total"] >= 26
    guides = client.get("/platform/resources?category=guides&q=GEPA").json()
    assert guides["total"] == 2
    suggestion = dict(name="A new Buddhist project", url="https://example.org/resource", category="projects",
                      description="A collaboratively reviewed translation project.", languages=["Tibetan"], tags=["Madhyamaka"])
    created = client.post("/platform/resources/suggestions", json=suggestion, headers=user_headers)
    assert created.status_code == 201 and created.json()["status"] == "pending"
    identifier = created.json()["id"]
    assert client.get("/platform/resources?q=collaboratively").json()["total"] == 0
    assert client.patch(f"/platform/resources/suggestions/{identifier}", json={"decision": "accepted"}, headers=user_headers).status_code == 403
    assert client.patch(f"/platform/resources/suggestions/{identifier}", json={"decision": "accepted"}, headers=admin_headers).status_code == 200
    assert client.get("/platform/resources?q=collaboratively").json()["total"] == 1
    assert client.post("/platform/resources/suggestions", json={**suggestion, "url": "javascript:alert(1)"}, headers=user_headers).status_code == 422


def test_pledges_never_become_available_budget(client, user_headers, admin_headers, clock):
    support = client.get("/platform/support").json()
    assert support["budget"]["remaining_usd"] is None
    commitments = {partner["name"]: partner["monthly_commitment_usd"] for partner in support["partners"]}
    assert commitments["Khyentse Foundation"] == 100
    assert "Buddha Educational Foundation" in commitments
    pledge = client.post("/platform/support/pledges", json={"amount_usd": 25, "frequency": "monthly"}, headers=user_headers)
    assert pledge.status_code == 201 and pledge.json()["status"] == "recorded"
    assert client.get("/platform/support").json()["budget"]["remaining_usd"] is None
    data = {"remaining_usd": 42, "spent_usd": 58, "reset_at": (clock() + datetime.timedelta(days=1)).isoformat(), "source": "Provider statement checked by the operator."}
    assert client.put("/platform/support/budget", json=data, headers=user_headers).status_code == 403
    assert client.put("/platform/support/budget", json=data, headers=admin_headers).json()["budget"]["remaining_usd"] == 42
    clock.advance(datetime.timedelta(days=2))
    expired = client.get("/platform/support").json()["budget"]
    assert expired["status"] == "expired" and expired["remaining_usd"] is None

@pytest.mark.parametrize("methods", [[], ["human", "script"], ["ai", "script"], ["human", "ai", "script"]])
def test_a_program_is_never_combined_with_another_way_of_grading(client, user_headers, methods):
    path = "/platform/evaluations"
    fields = dict(name="Example", task="question_answer", input_language="en", output_language="en")
    assert client.post(path, headers=user_headers, json=dict(fields, methods=["human"])).status_code == 201
    assert client.post(path, headers=user_headers, json=dict(fields, methods=methods)).status_code == 422
    evaluation = draft(client, user_headers)
    assert client.patch(path+"/"+evaluation["id"], headers=user_headers, json={"methods": methods}).status_code == 422


def test_people_and_an_ai_judge_need_the_questions_before_they_start(client, user_headers, provider):
    evaluation = draft(client, user_headers, methods=["ai", "human"])
    assert evaluation["methods"] == ["human", "ai"] and evaluation["shared_answers"]
    path = "/platform/evaluations/" + evaluation["id"]
    refused = client.post(path+"/publish", headers=user_headers)
    assert refused.status_code == 422 and "Add the questions" in refused.json()["detail"]
    assert client.patch(path, headers=user_headers, json={"methods": ["human"]}).json()["shared_answers"] is False
    assert publish(client, user_headers, evaluation)["methods"] == ["human"]


def test_owned_lists_only_the_evaluations_a_person_created_newest_first(client, user_headers, admin_headers, provider, db):
    from models.platform import Evaluation
    first = draft(client, user_headers, name="First draft")
    second = draft(client, user_headers, name="Second draft")
    other = draft(client, admin_headers, name="Admin draft")
    # The first draft changed last, so it comes first.
    db.get(Evaluation, uuid.UUID(first["id"])).updated_at = datetime.datetime(2030, 1, 1, tzinfo=datetime.timezone.utc)
    db.commit()
    names = lambda headers, query: [item["name"] for item in client.get(f"/platform/evaluations?{query}", headers=headers).json()["items"]]  # noqa: E731
    assert names(user_headers, "owned=true&sort=updated") == ["First draft", "Second draft"]
    assert names(admin_headers, "owned=true&sort=updated") == ["Admin draft"]
    # "mine" still means every evaluation an administrator manages.
    assert set(names(admin_headers, "mine=true")) >= {"First draft", "Second draft", "Admin draft"}
    assert names(user_headers, "owned=true&sort=updated&limit=1") == ["First draft"]
    # "active" leaves out archived evaluations, even the most recently changed.
    archived = db.get(Evaluation, uuid.UUID(second["id"]))
    archived.status = "archived"
    archived.updated_at = datetime.datetime(2031, 1, 1, tzinfo=datetime.timezone.utc)
    db.commit()
    assert names(user_headers, "owned=true&sort=updated")[0] == "Second draft"
    assert names(user_headers, "owned=true&sort=updated&active=true") == ["First draft"]
    assert client.get("/platform/evaluations?owned=true").status_code == 401
    assert client.get("/platform/evaluations?sort=newest").status_code == 422
    assert other["status"] == second["status"] == "draft"
