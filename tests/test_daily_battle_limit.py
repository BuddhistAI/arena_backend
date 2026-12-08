"""Daily Battle Limit: a signed-in user starts at most 10 Battles per UTC
day, across all Arena Challenges (``ARENA_DAILY_BATTLE_LIMIT``). A Battle
counts from its start, on the UTC day it was started, unless it becomes a
Failed Battle. The next start answers 429 with the limit, the number used and
``resets_at`` (the next 00:00 UTC). Admins are never limited.
"""

import datetime
import threading

import pytest

from models.user import User

from test_arena_challenges import arena_challenge  # noqa: F401
from test_battle_oversight import list_battles
from test_battle_start import pool, start_battle  # noqa: F401
from test_battle_vote import GPT, _wait_until_waiting_on_a_lock, ready_battle, vote


@pytest.fixture
def daily_limit(app, client):
    """Lower the Daily Battle Limit for one test: ``daily_limit(n)``. The
    client fixture's teardown clears it."""
    from service.arena_limits import arena_daily_battle_limit

    def set_limit(limit):
        app.dependency_overrides[arena_daily_battle_limit] = lambda: limit

    return set_limit


def failed_battle(client, headers, arena_challenge_id, model_gateway, battle_worker):
    """Start a Battle whose GPT side fails, so the Battle is Failed."""
    model_gateway.script(GPT, fail="provider returned 500")
    assert start_battle(client, headers, arena_challenge_id).status_code == 202
    battle_worker.drain()
    model_gateway.script(GPT, output="GPT translation")


def voted_battles(client, headers, arena_challenge_id, battle_worker, times):
    """Start, generate and vote on ``times`` Battles, one after the other."""
    for _ in range(times):
        battle_id = ready_battle(client, headers, arena_challenge_id, battle_worker)
        assert vote(client, headers, battle_id, "draw").status_code == 200


def test_the_eleventh_start_in_a_day_answers_429_with_the_limit_and_the_reset_time(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, battle_queue, clock
):
    clock.set(datetime.datetime(2026, 11, 26, 9, 30))
    voted_battles(client, user_headers, arena_challenge["id"], battle_worker, 10)

    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 429, response.text
    body = response.json()
    assert body["limit"] == 10
    assert body["used"] == 10
    assert body["resets_at"] == "2026-11-27T00:00:00Z"
    assert body["detail"]
    assert response.headers["Retry-After"] == str(14 * 3600 + 30 * 60)
    assert battle_queue.tasks.qsize() == 0
    assert len(list_battles(client, admin_headers, arena_challenge["id"]).json()) == 10


def test_failed_battles_do_not_count(
    client, pool, arena_challenge, user_headers, model_gateway, battle_worker, daily_limit
):
    daily_limit(1)
    for _ in range(3):
        failed_battle(client, user_headers, arena_challenge["id"], model_gateway, battle_worker)

    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 202, response.text


def quota(client, headers):
    return client.get("/arena/battles/quota", headers=headers)


def test_the_quota_counts_todays_battles_but_not_failed_ones(
    client, pool, arena_challenge, user_headers, model_gateway, battle_worker, daily_limit, clock
):
    daily_limit(3)
    clock.set(datetime.datetime(2026, 11, 26, 18, 47))
    voted_battles(client, user_headers, arena_challenge["id"], battle_worker, 1)
    failed_battle(client, user_headers, arena_challenge["id"], model_gateway, battle_worker)
    assert start_battle(client, user_headers, arena_challenge["id"]).status_code == 202

    response = quota(client, user_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "limit": 3,
        "used": 2,
        "remaining": 1,
        "resets_at": "2026-11-27T00:00:00Z",
        "exempt": False,
    }


def test_the_quota_says_admins_are_exempt(client, admin_headers):
    body = quota(client, admin_headers).json()

    assert body["exempt"] is True


def test_the_quota_signed_out_answers_401(client):
    assert quota(client, {}).status_code == 401


def test_a_battle_started_before_midnight_and_voted_after_counts_on_the_day_it_was_started(
    client, pool, arena_challenge, user_headers, battle_worker, daily_limit, clock
):
    daily_limit(1)
    clock.set(datetime.datetime(2026, 11, 26, 23, 58))
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    clock.set(datetime.datetime(2026, 11, 27, 0, 2))

    assert vote(client, user_headers, battle_id, "a").status_code == 200

    assert quota(client, user_headers).json()["used"] == 0
    assert start_battle(client, user_headers, arena_challenge["id"]).status_code == 202


def test_the_count_resets_at_midnight_utc(
    client, pool, arena_challenge, user_headers, battle_worker, daily_limit, clock
):
    daily_limit(1)
    clock.set(datetime.datetime(2026, 11, 26, 8, 0))
    voted_battles(client, user_headers, arena_challenge["id"], battle_worker, 1)
    clock.set(datetime.datetime(2026, 11, 26, 23, 59, 59))
    refused = start_battle(client, user_headers, arena_challenge["id"])
    assert refused.status_code == 429, refused.text
    assert refused.headers["Retry-After"] == "1"

    clock.set(datetime.datetime(2026, 11, 27, 0, 0))
    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 202, response.text
    assert quota(client, user_headers).json()["resets_at"] == "2026-11-28T00:00:00Z"


def test_the_limit_applies_across_arena_challenges(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, daily_limit
):
    from test_arena_challenges import create_arena_challenge

    daily_limit(1)
    voted_battles(client, user_headers, arena_challenge["id"], battle_worker, 1)
    other = create_arena_challenge(client, admin_headers, name="Tibetan to Chinese", target_language="zh").json()

    response = start_battle(client, user_headers, other["id"])

    assert response.status_code == 429, response.text
    assert response.json()["used"] == 1


def test_admins_are_never_refused_for_the_limit(
    client, pool, arena_challenge, admin_headers, battle_worker, daily_limit
):
    daily_limit(1)
    voted_battles(client, admin_headers, arena_challenge["id"], battle_worker, 2)

    response = start_battle(client, admin_headers, arena_challenge["id"])

    assert response.status_code == 202, response.text


def test_an_open_battle_answers_409_before_the_limit_answers_429(
    client, pool, arena_challenge, user_headers, daily_limit
):
    daily_limit(1)
    open_battle = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 409, response.text
    assert response.json()["battle_id"] == open_battle


def test_the_limit_defaults_to_10(client, user_headers, monkeypatch):
    monkeypatch.delenv("ARENA_DAILY_BATTLE_LIMIT", raising=False)

    assert quota(client, user_headers).json()["limit"] == 10


def test_arena_daily_battle_limit_sets_the_limit(
    client, pool, arena_challenge, user_headers, battle_worker, monkeypatch
):
    monkeypatch.setenv("ARENA_DAILY_BATTLE_LIMIT", "1")
    voted_battles(client, user_headers, arena_challenge["id"], battle_worker, 1)

    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 429, response.text
    assert response.json()["limit"] == 1
    assert quota(client, user_headers).json() == {
        "limit": 1, "used": 1, "remaining": 0, "resets_at": "2026-11-27T00:00:00Z", "exempt": False
    }


def test_two_starts_at_once_with_one_battle_left_never_both_pass(
    client, pool, arena_challenge, make_user, headers_for, battle_worker, battle_queue, daily_limit, db
):
    """Both starts are checked one after the other under the user's row
    lock. The one that comes second meets the first one's Open Battle, so it
    answers 409 rather than 429; either way only one Battle is stored."""
    daily_limit(2)
    user = make_user()
    voted_battles(client, headers_for(user), arena_challenge["id"], battle_worker, 1)
    # Hold the user's row while both starts arrive, so they run at the same time.
    db.query(User).filter(User.id == user.id).with_for_update().one()
    answers = []

    def start():
        answers.append(start_battle(client, headers_for(user), arena_challenge["id"]).status_code)

    starts = [threading.Thread(target=start) for _ in range(2)]
    for thread in starts:
        thread.start()
    _wait_until_waiting_on_a_lock(db, 2)
    db.rollback()
    for thread in starts:
        thread.join(timeout=5)

    assert sorted(answers) == [202, 409]
    assert battle_queue.tasks.qsize() == 1
    assert quota(client, headers_for(user)).json()["used"] == 2
