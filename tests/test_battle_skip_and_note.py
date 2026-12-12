"""Skipping a Battle and leaving a note: an evaluator can move on from their
Open Battle without voting (no Rating moves, the next Battle can start),
and can leave a note with a Vote or a Skip.

OpenRouter is the in-memory ``model_gateway``.
"""

import pytest

from test_arena_challenges import arena_challenge, openrouter  # noqa: F401  (fixtures)
from test_arena_questions import add_questions, start_preset_battle
from test_battle_start import read_battle, start_battle


def skip(client, headers, battle_id, body=None):
    return client.post(f"/arena/battles/{battle_id}/skip", json=body, headers=headers)


def vote(client, headers, battle_id, body):
    return client.post(f"/arena/battles/{battle_id}/vote", json=body, headers=headers)


def ratings(client, arena_challenge_id):
    response = client.get(f"/arena/challenges/{arena_challenge_id}/leaderboard")
    return response.json() if response.status_code == 200 else None


def test_a_ready_battle_can_be_skipped_and_the_next_one_started(
    client, arena_challenge, user_headers, battle_worker
):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    response = skip(client, user_headers, battle_id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "skipped"
    assert response.json()["model_a"] is None  # still blind
    assert client.get("/arena/battles/open", headers=user_headers).status_code == 204
    assert start_battle(client, user_headers, arena_challenge["id"]).status_code == 202


def test_a_generating_battle_can_be_skipped_and_the_worker_leaves_it_skipped(
    client, arena_challenge, user_headers, battle_worker
):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    skip(client, user_headers, battle_id)
    battle_worker.drain()

    assert read_battle(client, user_headers, battle_id)["status"] == "skipped"


def test_skipping_moves_no_rating(client, arena_challenge, user_headers, battle_worker):
    before = ratings(client, arena_challenge["id"])
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    skip(client, user_headers, battle_id)

    assert ratings(client, arena_challenge["id"]) == before
    from test_arena_challenges import listed

    assert listed(client)[arena_challenge["id"]]["battle_count"] == 0


def test_a_skip_keeps_its_note(client, arena_challenge, user_headers, battle_worker):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    response = skip(client, user_headers, battle_id, {"note": "  Both misread the question.  "})

    assert response.json()["note"] == "Both misread the question."


def test_only_the_starter_can_skip(client, arena_challenge, user_headers, admin_headers, battle_worker):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    assert skip(client, admin_headers, battle_id).status_code == 403


def test_a_voted_battle_cannot_be_skipped(client, arena_challenge, user_headers, battle_worker):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()
    vote(client, user_headers, battle_id, {"result": "a"})

    assert skip(client, user_headers, battle_id).status_code == 409


def test_a_vote_keeps_its_note(client, arena_challenge, user_headers, battle_worker):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    response = vote(client, user_headers, battle_id, {"result": "b", "note": "B cites MMK 24.18 correctly."})

    assert response.status_code == 200, response.text
    assert response.json()["note"] == "B cites MMK 24.18 correctly."
    assert read_battle(client, user_headers, battle_id)["note"] == "B cites MMK 24.18 correctly."


@pytest.mark.parametrize("note, stored", [("", None), ("   ", None), (None, None)])
def test_an_empty_note_is_no_note(client, arena_challenge, user_headers, battle_worker, note, stored):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    assert vote(client, user_headers, battle_id, {"result": "a", "note": note}).json()["note"] is stored


def test_a_note_longer_than_2000_characters_is_refused(client, arena_challenge, user_headers, battle_worker):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    assert vote(client, user_headers, battle_id, {"result": "a", "note": "x" * 2001}).status_code == 422
    assert skip(client, user_headers, battle_id, {"note": "x" * 2001}).status_code == 422


def test_a_skipped_preset_question_is_not_given_again_before_the_others(
    client, arena_challenge, admin_headers, user_headers, battle_worker
):
    add_questions(client, admin_headers, arena_challenge["id"], ["Question one?", "Question two?"])
    first = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()
    first_number = read_battle(client, user_headers, first)["question_number"]
    skip(client, user_headers, first)

    second = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    assert read_battle(client, user_headers, second)["question_number"] != first_number
