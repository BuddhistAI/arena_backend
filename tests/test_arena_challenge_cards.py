"""What the Human Eval page shows on each Arena Challenge's card: an optional
description the admin writes (and can change at any time, unlike the Arena
Prompt) and how many Battles have been voted on in it.

OpenRouter is the in-memory ``model_gateway``.
"""

import pytest

from test_arena_challenges import (  # noqa: F401  (arena_challenge, openrouter are fixtures)
    arena_challenge,
    create_arena_challenge,
    listed,
    openrouter,
)
from test_battle_start import start_battle

DESCRIPTION = "Emptiness, dependent origination and the two truths."


def edit(client, headers, arena_challenge_id, body):
    return client.patch(f"/arena/challenges/{arena_challenge_id}", json=body, headers=headers)


def test_an_arena_challenge_has_no_description_unless_the_admin_gives_one(client, openrouter, admin_headers):
    plain = create_arena_challenge(client, admin_headers).json()
    described = create_arena_challenge(client, admin_headers, name="Madhyamaka", description=f"  {DESCRIPTION} ").json()

    assert plain["description"] is None
    assert described["description"] == DESCRIPTION
    assert listed(client)[described["id"]]["description"] == DESCRIPTION


def test_a_description_longer_than_300_characters_is_refused(client, openrouter, admin_headers):
    assert create_arena_challenge(client, admin_headers, description="x" * 301).status_code == 422


def test_an_admin_changes_or_removes_the_description_and_keeps_the_name(client, arena_challenge, admin_headers):
    changed = edit(client, admin_headers, arena_challenge["id"], {"description": DESCRIPTION})
    removed = edit(client, admin_headers, arena_challenge["id"], {"description": ""})

    assert changed.status_code == 200, changed.text
    assert changed.json()["description"] == DESCRIPTION
    assert changed.json()["name"] == arena_challenge["name"]
    assert removed.json()["description"] is None


def test_name_and_description_can_change_together(client, arena_challenge, admin_headers):
    response = edit(client, admin_headers, arena_challenge["id"], {"name": "Madhyamaka", "description": DESCRIPTION})

    assert (response.json()["name"], response.json()["description"]) == ("Madhyamaka", DESCRIPTION)


@pytest.mark.parametrize("body", [{}, {"description": None}, {"name": "  "}])
def test_an_edit_with_nothing_to_change_is_refused(client, arena_challenge, admin_headers, body):
    assert edit(client, admin_headers, arena_challenge["id"], body).status_code == 422


def test_only_admins_change_the_description(client, arena_challenge, user_headers):
    assert edit(client, user_headers, arena_challenge["id"], {"description": DESCRIPTION}).status_code == 403


def test_the_battle_count_counts_voted_battles_only(
    client, arena_challenge, user_headers, make_user, headers_for, battle_worker
):
    assert listed(client)[arena_challenge["id"]]["battle_count"] == 0
    voted_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()
    client.post(f"/arena/battles/{voted_id}/vote", json={"result": "a"}, headers=user_headers)
    other = headers_for(make_user(name="other"))
    start_battle(client, other, arena_challenge["id"])  # open, not voted
    battle_worker.drain()

    assert listed(client)[arena_challenge["id"]]["battle_count"] == 1
