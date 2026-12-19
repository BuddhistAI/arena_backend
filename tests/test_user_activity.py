"""The counts on a person's own profile."""
from test_arena_challenges import arena_challenge  # noqa: F401
from test_battle_start import pool  # noqa: F401  (a fixture)
from test_battle_vote import ready_battle, vote
from test_platform import accept, contribute, draft, provider  # noqa: F401  (provider is a fixture)


def activity(client, headers):
    response = client.get("/users/me/activity", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_nothing_yet(client, user_headers):
    assert activity(client, user_headers) == {
        "votes": 0, "challenges_voted_in": 0, "questions_accepted": 0, "evaluations_created": 0}
    assert client.get("/users/me/activity").status_code in (401, 403)


def test_counts_only_votes_cast(client, pool, arena_challenge, user_headers, battle_worker):
    first = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    assert vote(client, user_headers, first, "a").status_code == 200
    second = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    assert vote(client, user_headers, second, "draw").status_code == 200
    ready_battle(client, user_headers, arena_challenge["id"], battle_worker)  # ready, never voted
    counts = activity(client, user_headers)
    assert counts["votes"] == 2 and counts["challenges_voted_in"] == 1


def test_counts_accepted_questions_in_others_evaluations(client, user_headers, admin_headers, provider):
    mine = draft(client, user_headers)
    theirs = draft(client, admin_headers, participant_access="public")
    client.post(f"/platform/evaluations/{theirs['id']}/publish", headers=admin_headers)
    accept(client, admin_headers, contribute(client, user_headers, theirs,
        {"id": "s1", "input": "What are the three marks?"}, {"id": "s2", "input": "Name the five aggregates."}))
    contribute(client, user_headers, theirs, {"id": "s3", "input": "Still waiting for review."})
    # Questions added to one's own evaluation are not suggestions.
    accept(client, user_headers, contribute(client, user_headers, mine, {"id": "own", "input": "My own question."}))
    counts = activity(client, user_headers)
    assert counts["questions_accepted"] == 2 and counts["evaluations_created"] == 1
