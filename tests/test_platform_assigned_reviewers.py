"""Public discovery/results do not grant participation in assigned voting."""
import uuid

from test_platform import cases, draft, provider, publish
from test_battle_vote import vote
from test_platform_result_summary import ready_battle


def assigned_evaluation(client, headers):
    evaluation = publish(client, headers, draft(client, headers, methods=["human"],
                                               participant_access="team", result_visibility="public"))
    cases(client, headers, evaluation)
    return evaluation


def members_path(evaluation):
    return f"/platform/evaluations/{evaluation['id']}/members"


def test_assigned_voting_is_publicly_readable_and_non_admin_creator_can_vote(
    client, user_headers, provider, make_user, headers_for, battle_worker, db,
):
    from models import ArenaChallengeEvaluator, User
    evaluation = assigned_evaluation(client, user_headers)
    owner_id = user_headers["Authorization"].removeprefix("Bearer ")
    assert db.get(User, owner_id).role != "admin"
    legacy_copy = db.get(ArenaChallengeEvaluator, (uuid.UUID(evaluation["arena_id"]), owner_id))
    if legacy_copy is not None:
        db.delete(legacy_copy)
        db.commit()
    assert db.get(ArenaChallengeEvaluator, (uuid.UUID(evaluation["arena_id"]), owner_id)) is None
    outsider = make_user(name="public-reader")
    for headers in ({}, headers_for(outsider)):
        detail = client.get(f"/platform/evaluations/{evaluation['id']}", headers=headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["can_view_results"] and not detail.json()["can_participate"]
        assert "prompt" not in detail.json()
        assert client.get(f"/platform/evaluations/{evaluation['id']}/dataset", headers=headers).status_code == 404
        assert client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=human", headers=headers).status_code == 200
        assert evaluation["id"] in {row["id"] for row in client.get("/platform/evaluations", headers=headers).json()["items"]}
    owner_arena = next(row for row in client.get("/arena/challenges", headers=user_headers).json() if row["id"] == evaluation["arena_id"])
    assert owner_arena["can_battle"]
    battle_id = ready_battle(client, user_headers, evaluation["arena_id"], battle_worker)
    assert vote(client, user_headers, battle_id, "a").status_code == 200
    public = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=human").json()
    assert public["total_votes"] == 1 and len(public["rows"]) == 2
    assert public["result_summary"]["status"] == "in_progress"


def test_platform_assignments_are_authoritative_and_outsiders_cannot_self_assign(
    client, user_headers, provider, make_user, headers_for, battle_worker, db, clock,
):
    from models import ArenaChallengeEvaluator
    from models.platform import EvaluationMember
    evaluation = assigned_evaluation(client, user_headers)
    reviewer = make_user(name="assigned-reviewer")
    outsider = make_user(name="unassigned-reviewer")
    reviewer_headers, outsider_headers = headers_for(reviewer), headers_for(outsider)
    assert client.post(members_path(evaluation), headers=user_headers,
                       json={"username_or_email": reviewer.username}).status_code == 201
    arena_id, evaluation_id = uuid.UUID(evaluation["arena_id"]), uuid.UUID(evaluation["id"])
    legacy_copy = db.get(ArenaChallengeEvaluator, (arena_id, reviewer.id))
    assert legacy_copy is not None
    db.delete(legacy_copy)
    # Conversely, a stale legacy record must not grant native participation.
    db.add(ArenaChallengeEvaluator(arena_challenge_id=arena_id, user_id=outsider.id,
                                  added_by=evaluation.get("owner_id") or user_headers["Authorization"].removeprefix("Bearer "),
                                  added_at=clock()))
    db.commit()
    assert db.get(EvaluationMember, (evaluation_id, reviewer.id)) is not None
    reviewer_arena = next(row for row in client.get("/arena/challenges", headers=reviewer_headers).json() if row["id"] == evaluation["arena_id"])
    outsider_arena = next(row for row in client.get("/arena/challenges", headers=outsider_headers).json() if row["id"] == evaluation["arena_id"])
    assert reviewer_arena["can_battle"] and not outsider_arena["can_battle"]
    refused = client.post("/arena/battles", json={"arena_challenge_id": evaluation["arena_id"]}, headers=outsider_headers)
    assert refused.status_code == 403, refused.text
    assert client.post(members_path(evaluation), json={"user_id": outsider.id}, headers=outsider_headers).status_code == 403
    assert client.get(members_path(evaluation), headers=outsider_headers).status_code == 403
    assert client.patch(f"/platform/evaluations/{evaluation['id']}", json={"participant_access": "public"}, headers=outsider_headers).status_code == 403
    assert client.post(f"/arena/challenges/{arena_id}/evaluators", json={"user": outsider.username}, headers=outsider_headers).status_code in (403, 404, 405)
    battle_id = ready_battle(client, reviewer_headers, evaluation["arena_id"], battle_worker)
    assert vote(client, reviewer_headers, battle_id, "a").status_code == 200


def test_removed_reviewer_cannot_vote_a_ready_battle_and_past_ratings_stay_public(
    client, user_headers, provider, make_user, headers_for, battle_worker, db,
):
    from models import Battle, Rating
    from models.battle import BattleStatus
    evaluation = assigned_evaluation(client, user_headers)
    reviewer = make_user(name="revoked-reviewer")
    reviewer_headers = headers_for(reviewer)
    assert client.post(members_path(evaluation), json={"user_id": reviewer.id}, headers=user_headers).status_code == 201
    historical = ready_battle(client, reviewer_headers, evaluation["arena_id"], battle_worker)
    assert vote(client, reviewer_headers, historical, "a").status_code == 200
    pending = ready_battle(client, reviewer_headers, evaluation["arena_id"], battle_worker)
    before = [(row.arena_model_id, row.rating, row.vote_count) for row in db.query(Rating).order_by(Rating.arena_model_id)]
    assert client.delete(f"{members_path(evaluation)}/{reviewer.id}", headers=user_headers).status_code == 204
    refused = vote(client, reviewer_headers, pending, "b")
    assert refused.status_code == 403, refused.text
    assert "no longer have permission" in refused.json()["detail"]
    db.expire_all()
    assert db.get(Battle, uuid.UUID(pending)).status == BattleStatus.READY
    assert db.get(Battle, uuid.UUID(historical)).status == BattleStatus.VOTED
    after = [(row.arena_model_id, row.rating, row.vote_count) for row in db.query(Rating).order_by(Rating.arena_model_id)]
    assert after == before
    public = client.get(f"/platform/evaluations/{evaluation['id']}/leaderboard?method=human")
    assert public.status_code == 200 and public.json()["total_votes"] == 1
    assert len(public.json()["rows"]) == 2


def test_owner_listed_as_a_reviewer_can_still_publish(
    client, user_headers, provider, make_user, db,
):
    from models import ArenaChallengeEvaluator
    owner_id = user_headers["Authorization"].removeprefix("Bearer ")
    reviewer = make_user(name="second-reviewer")
    evaluation = draft(client, user_headers, methods=["human"], participant_access="team")
    for user_id in (owner_id, reviewer.id):
        assert client.post(members_path(evaluation), json={"user_id": user_id}, headers=user_headers).status_code == 201
    evaluation = publish(client, user_headers, evaluation)
    assert evaluation["status"] == "published"
    evaluators = db.query(ArenaChallengeEvaluator).filter_by(arena_challenge_id=uuid.UUID(evaluation["arena_id"]))
    assert sorted(row.user_id for row in evaluators) == sorted([owner_id, reviewer.id])
