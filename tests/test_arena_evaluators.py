"""Arena Evaluators: an admin can restrict an Arena Challenge to the users
they add as its Arena Evaluators. Its access is then ``evaluators``: only
those users and admins may start Battles there. Every Arena Challenge is
still listed, so its Arena Leaderboard stays public, with ``can_battle``
telling each user whether they may battle in it. A new Arena Challenge is
``open`` unless the admin says otherwise, as every Arena Challenge was
before.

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


def evaluators_path(arena_challenge_id):
    return f"/arena/challenges/{arena_challenge_id}/evaluators"


def add_evaluator(client, headers, arena_challenge_id, user):
    return client.post(evaluators_path(arena_challenge_id), json={"user": user}, headers=headers)


def remove_evaluator(client, headers, arena_challenge_id, user_id):
    return client.delete(f"{evaluators_path(arena_challenge_id)}/{user_id}", headers=headers)


def evaluators_of(client, headers, arena_challenge_id):
    response = client.get(evaluators_path(arena_challenge_id), headers=headers)
    assert response.status_code == 200, response.text
    return [evaluator["username"] for evaluator in response.json()]


def set_access(client, headers, arena_challenge_id, access):
    return client.put(f"/arena/challenges/{arena_challenge_id}/access", json={"access": access}, headers=headers)


def listed_for(client, headers):
    response = client.get("/arena/challenges", headers=headers)
    assert response.status_code == 200, response.text
    return {arena_challenge["id"]: arena_challenge for arena_challenge in response.json()}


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


def test_an_unknown_access_is_refused(client, openrouter, admin_headers):
    response = create_arena_challenge(client, admin_headers, access="secret")

    assert response.status_code == 422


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


def test_an_admin_adds_evaluators_by_username_or_email_ignoring_case(client, restricted, make_user, admin_headers):
    make_user(name="tashi")
    make_user(name="dolma")

    by_name = add_evaluator(client, admin_headers, restricted["id"], "Tashi")
    by_email = add_evaluator(client, admin_headers, restricted["id"], " DOLMA@example.org ")

    assert by_name.status_code == 201, by_name.text
    assert by_email.status_code == 201, by_email.text
    assert by_name.json()["user_id"] == "auth0|tashi"
    assert by_name.json()["votes"] == 0
    assert sorted(evaluators_of(client, admin_headers, restricted["id"])) == ["dolma", "tashi"]


def test_adding_someone_who_never_signed_in_answers_404(client, restricted, admin_headers):
    response = add_evaluator(client, admin_headers, restricted["id"], "nobody@example.org")

    assert response.status_code == 404
    assert "nobody@example.org" in response.json()["detail"]


def test_adding_the_same_evaluator_twice_answers_409(client, restricted, make_user, admin_headers):
    make_user(name="tashi")
    add_evaluator(client, admin_headers, restricted["id"], "tashi")

    response = add_evaluator(client, admin_headers, restricted["id"], "tashi@example.org")

    assert response.status_code == 409
    assert evaluators_of(client, admin_headers, restricted["id"]) == ["tashi"]


def test_a_removed_evaluator_can_no_longer_start_battles(client, restricted, make_user, headers_for, admin_headers):
    evaluator = make_user(name="evaluator")
    add_evaluator(client, admin_headers, restricted["id"], "evaluator")

    response = remove_evaluator(client, admin_headers, restricted["id"], evaluator.id)

    assert response.status_code == 204
    assert evaluators_of(client, admin_headers, restricted["id"]) == []
    assert start_battle(client, headers_for(evaluator), restricted["id"]).status_code == 403


def test_removing_someone_who_is_not_an_evaluator_answers_404(client, restricted, make_user, admin_headers):
    outsider = make_user(name="outsider")

    assert remove_evaluator(client, admin_headers, restricted["id"], outsider.id).status_code == 404


def test_opening_a_restricted_arena_challenge_lets_anyone_battle_and_keeps_its_evaluators(
    client, restricted, make_user, headers_for, admin_headers
):
    make_user(name="evaluator")
    outsider = make_user(name="outsider")
    add_evaluator(client, admin_headers, restricted["id"], "evaluator")

    response = set_access(client, admin_headers, restricted["id"], "open")

    assert response.status_code == 200
    assert response.json()["access"] == "open"
    assert start_battle(client, headers_for(outsider), restricted["id"]).status_code == 202
    assert evaluators_of(client, admin_headers, restricted["id"]) == ["evaluator"]


def test_evaluators_are_listed_with_their_votes_there(
    client, restricted, make_user, headers_for, admin_headers, battle_worker
):
    evaluator = make_user(name="evaluator")
    add_evaluator(client, admin_headers, restricted["id"], "evaluator")
    battle_id = start_battle(client, headers_for(evaluator), restricted["id"]).json()["id"]
    battle_worker.drain()
    voted = client.post(f"/arena/battles/{battle_id}/vote", json={"result": "a"}, headers=headers_for(evaluator))
    assert voted.status_code == 200, voted.text

    listed_evaluators = client.get(evaluators_path(restricted["id"]), headers=admin_headers).json()

    assert [(e["username"], e["votes"]) for e in listed_evaluators] == [("evaluator", 1)]


@pytest.mark.parametrize(
    "request_",
    [
        lambda client, h, cid: client.get(evaluators_path(cid), headers=h),
        lambda client, h, cid: add_evaluator(client, h, cid, "someone"),
        lambda client, h, cid: remove_evaluator(client, h, cid, "auth0|someone"),
        lambda client, h, cid: set_access(client, h, cid, "evaluators"),
    ],
)
def test_only_admins_manage_who_can_battle(client, arena_challenge, user_headers, request_):
    assert request_(client, user_headers, arena_challenge["id"]).status_code == 403


def test_a_closed_arena_challenges_access_and_evaluators_cannot_change(
    client, arena_challenge, make_user, admin_headers
):
    make_user(name="evaluator")
    client.post(f"/arena/challenges/{arena_challenge['id']}/close", headers=admin_headers)

    assert set_access(client, admin_headers, arena_challenge["id"], "evaluators").status_code == 409
    assert add_evaluator(client, admin_headers, arena_challenge["id"], "evaluator").status_code == 409


def test_an_unknown_arena_challenge_answers_404(client, admin_headers):
    missing = "00000000-0000-0000-0000-000000000000"

    assert client.get(evaluators_path(missing), headers=admin_headers).status_code == 404
    assert set_access(client, admin_headers, missing, "open").status_code == 404
