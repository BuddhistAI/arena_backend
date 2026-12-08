"""One Open Battle per user: a Battle that is generating or ready must be
voted on before its user starts another, in any Arena Challenge; there is no
skip. The Open Battle endpoint gives it back, so the Arena page can resume it.
"""

import threading
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from models.battle import Battle, BattleStatus
from models.user import User
from test_arena_challenges import arena_challenge, create_arena_challenge  # noqa: F401
from test_battle_start import pool, start_battle  # noqa: F401
from test_battle_vote import _wait_until_waiting_on_a_lock, ready_battle, vote


def test_a_second_start_while_one_is_generating_answers_409_with_its_id(
    client, pool, arena_challenge, user_headers, battle_queue
):
    open_battle = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    again = start_battle(client, user_headers, arena_challenge["id"])

    assert again.status_code == 409, again.text
    assert again.json()["battle_id"] == open_battle
    assert again.json()["detail"]
    assert battle_queue.tasks.qsize() == 1


def test_a_ready_battle_blocks_a_start_in_another_arena_challenge(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    open_battle = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    other = create_arena_challenge(client, admin_headers, name="Tibetan to Chinese", target_language="zh").json()

    again = start_battle(client, user_headers, other["id"])

    assert again.status_code == 409, again.text
    assert again.json()["battle_id"] == open_battle


def test_after_voting_on_the_open_battle_its_user_can_start_another(
    client, pool, arena_challenge, user_headers, battle_worker
):
    voted = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    assert vote(client, user_headers, voted, "draw").status_code == 200

    again = start_battle(client, user_headers, arena_challenge["id"])

    assert again.status_code == 202, again.text
    assert again.json()["id"] != voted


def test_another_users_open_battle_does_not_block_a_start(
    client, pool, arena_challenge, make_user, headers_for
):
    first, second = headers_for(make_user(name="first")), headers_for(make_user(name="second"))
    assert start_battle(client, first, arena_challenge["id"]).status_code == 202

    assert start_battle(client, second, arena_challenge["id"]).status_code == 202


def open_battle(client, headers):
    return client.get("/arena/battles/open", headers=headers)


def test_the_open_battle_endpoint_answers_204_when_there_is_none(client, user_headers):
    response = open_battle(client, user_headers)

    assert response.status_code == 204, response.text
    assert response.content == b""


def test_the_open_battle_endpoint_returns_a_generating_battle_without_models(
    client, pool, arena_challenge, user_headers
):
    started = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    response = open_battle(client, user_headers)

    assert response.status_code == 200, response.text
    battle = response.json()
    assert battle["id"] == started
    assert battle["status"] == "generating"
    assert battle["arena_challenge_id"] == arena_challenge["id"]
    assert battle["model_a"] is None and battle["model_b"] is None


def test_the_open_battle_endpoint_returns_a_ready_battle_with_outputs_but_no_models(
    client, pool, arena_challenge, user_headers, battle_worker
):
    ready = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)

    battle = open_battle(client, user_headers).json()

    assert battle["id"] == ready
    assert battle["status"] == "ready"
    assert battle["output_a"] and battle["output_b"]
    assert battle["model_a"] is None and battle["model_b"] is None
    assert "usage_a" not in battle and "error_message" not in battle


def test_an_admins_open_battle_also_hides_its_models_until_voted(
    client, pool, arena_challenge, admin_headers, battle_worker
):
    ready_battle(client, admin_headers, arena_challenge["id"], battle_worker)

    battle = open_battle(client, admin_headers).json()

    assert battle["model_a"] is None and battle["model_b"] is None


def test_once_voted_or_failed_there_is_no_open_battle(
    client, pool, arena_challenge, user_headers, model_gateway, battle_worker
):
    voted = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    vote(client, user_headers, voted, "a")
    assert open_battle(client, user_headers).status_code == 204

    model_gateway.script("openai/gpt-5", fail="provider returned 500")
    start_battle(client, user_headers, arena_challenge["id"])
    battle_worker.drain()

    assert open_battle(client, user_headers).status_code == 204


def test_the_open_battle_is_only_its_users(client, pool, arena_challenge, make_user, headers_for):
    starter, other = headers_for(make_user(name="starter")), headers_for(make_user(name="other"))
    start_battle(client, starter, arena_challenge["id"])

    assert open_battle(client, other).status_code == 204


def test_the_open_battle_endpoint_signed_out_answers_401(client):
    assert open_battle(client, {}).status_code == 401


def _battle_like(db, battle_id, status):
    """A copy of the stored Battle ``battle_id`` with a new id and ``status``,
    not yet added: a Battle inserted without going through the start."""
    db.expire_all()
    stored = db.get(Battle, uuid.UUID(battle_id))
    return Battle(
        arena_challenge_id=stored.arena_challenge_id,
        user_id=stored.user_id,
        input_text=stored.input_text,
        model_a=stored.model_a,
        model_b=stored.model_b,
        status=status,
        created_at=stored.created_at,
    )


@pytest.mark.parametrize("status", [BattleStatus.GENERATING, BattleStatus.READY])
def test_the_database_refuses_a_second_open_battle_for_a_user(
    client, pool, arena_challenge, user_headers, db, status
):
    started = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    db.add(_battle_like(db, started, status))

    with pytest.raises(IntegrityError, match="uq_battle_open_per_user"):
        db.commit()
    db.rollback()


def test_the_database_keeps_any_number_of_voted_and_failed_battles_next_to_the_open_one(
    client, pool, arena_challenge, user_headers, db
):
    started = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    for status in (BattleStatus.VOTED, BattleStatus.VOTED, BattleStatus.FAILED, BattleStatus.FAILED):
        db.add(_battle_like(db, started, status))
    db.commit()


def test_a_start_that_got_past_the_check_still_answers_409_with_the_open_battles_id(
    client, pool, arena_challenge, user_headers, battle_queue, monkeypatch
):
    """Should a start ever skip the check, the database's index refuses the
    second Open Battle and the start answers as if the check had caught it."""
    open_battle = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    monkeypatch.setattr("service.battles._reserve", lambda db, user, now: None)

    again = start_battle(client, user_headers, arena_challenge["id"])

    assert again.status_code == 409, again.text
    assert again.json()["battle_id"] == open_battle
    assert battle_queue.tasks.qsize() == 1


def test_two_starts_at_once_by_the_same_user_open_one_battle(
    client, pool, arena_challenge, make_user, headers_for, battle_queue, db
):
    user = make_user()
    # Hold the user's row while both starts arrive, so they run at the same time.
    db.query(User).filter(User.id == user.id).with_for_update().one()
    answers = []

    def start():
        answers.append(start_battle(client, headers_for(user), arena_challenge["id"]))

    starts = [threading.Thread(target=start) for _ in range(2)]
    for thread in starts:
        thread.start()
    _wait_until_waiting_on_a_lock(db, 2)
    db.rollback()
    for thread in starts:
        thread.join(timeout=5)

    assert sorted(answer.status_code for answer in answers) == [202, 409]
    started = next(answer for answer in answers if answer.status_code == 202)
    refused = next(answer for answer in answers if answer.status_code == 409)
    assert refused.json()["battle_id"] == started.json()["id"]
    assert battle_queue.tasks.qsize() == 1
