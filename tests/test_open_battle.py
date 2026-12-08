"""One Open Battle per user: a Battle that is generating or ready must be
voted on before its user starts another, in any Arena Challenge; there is no
skip. The Open Battle endpoint gives it back, so the Arena page can resume it.
"""

from test_arena_challenges import arena_challenge, create_arena_challenge  # noqa: F401
from test_battle_start import pool, start_battle  # noqa: F401
from test_battle_vote import ready_battle, vote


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
