"""Arena Evaluators: an Arena Challenge can be restricted to its Arena
Evaluators. Its access is then ``evaluators``: only those users and admins
may start Battles there. Every Arena Challenge is still listed, so its Arena
Leaderboard stays public, with ``can_battle`` telling each user whether they
may battle in it. A new Arena Challenge is ``open``.

OpenRouter is the in-memory ``model_gateway``.
"""

import pytest
from test_battle_start import start_battle  # noqa: F401
from arena_setup import add_evaluator, arena_challenge, create_arena_challenge, listed, listed_for, openrouter, set_access  # noqa: F401


@pytest.fixture
def restricted(client, arena_challenge, admin_headers):
    """``arena_challenge``, restricted to its Arena Evaluators (none yet)."""
    response = set_access(client, admin_headers, arena_challenge["id"], "evaluators")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_new_arena_challenge_is_open_unless_the_admin_restricts_it(client, openrouter, admin_headers):
    open_one = create_arena_challenge(client, admin_headers).json()
    restricted_one = create_arena_challenge(client, admin_headers, name="Madhyamaka", access="evaluators").json()

    assert open_one["access"] == "open"
    assert restricted_one["access"] == "evaluators"


def test_anyone_signed_in_may_battle_in_an_open_arena_challenge(client, arena_challenge, user_headers):
    assert listed_for(client, user_headers)[arena_challenge["id"]]["can_battle"] is True
    assert start_battle(client, user_headers, arena_challenge["id"]).status_code == 202


def test_only_its_evaluators_may_battle_in_a_restricted_arena_challenge(
    client, restricted, make_user, headers_for, admin_headers
):
    evaluator, outsider = make_user(name="evaluator"), make_user(name="outsider")
    add_evaluator(client, admin_headers, restricted["id"], "evaluator")

    refused = start_battle(client, headers_for(outsider), restricted["id"])
    started = start_battle(client, headers_for(evaluator), restricted["id"])

    assert refused.status_code == 403
    assert "Arena Evaluators" in refused.json()["detail"]
    assert started.status_code == 202


def test_admins_may_always_battle_in_a_restricted_arena_challenge(client, restricted, admin_headers):
    assert start_battle(client, admin_headers, restricted["id"]).status_code == 202


def test_a_restricted_arena_challenge_is_still_listed_for_everyone_but_only_its_evaluators_may_battle(
    client, restricted, make_user, headers_for, admin_headers
):
    evaluator, outsider = make_user(name="evaluator"), make_user(name="outsider")
    add_evaluator(client, admin_headers, restricted["id"], "evaluator")

    assert listed(client)[restricted["id"]]["can_battle"] is False  # anonymous visitor
    assert listed_for(client, headers_for(outsider))[restricted["id"]]["can_battle"] is False
    assert listed_for(client, headers_for(evaluator))[restricted["id"]]["can_battle"] is True
    assert listed_for(client, admin_headers)[restricted["id"]]["can_battle"] is True


