"""The Arena Leaderboard: an Arena Challenge's Arena Models ordered by Rating,
each with its display name, Rating and Vote count. Anyone may read it, signed
in or not.
"""

from arena_setup import arena_challenge, create_arena_challenge  # noqa: F401
from arena_setup import add_to_pool, close_arena_challenge, remove_from_pool
from test_battle_start import POOL, pool  # noqa: F401
from test_battle_vote import CLAUDE, GPT, ready_battle, set_rating, vote_for


def leaderboard(client, arena_challenge_id, headers=None):
    response = client.get(f"/arena/challenges/{arena_challenge_id}/leaderboard", headers=headers or {})
    assert response.status_code == 200, response.text
    return response.json()


def standings(client, arena_challenge_id):
    """{Arena Model id: (Rating, Vote count)} on the Arena Leaderboard."""
    return {e["arena_model_id"]: (e["rating"], e["vote_count"]) for e in leaderboard(client, arena_challenge_id)}


def voted_battle(client, arena_challenge_id, user_headers, admin_headers, battle_worker, choice):
    battle_id = ready_battle(client, user_headers, arena_challenge_id, battle_worker)
    response = vote_for(client, user_headers, admin_headers, battle_id, choice)
    assert response.status_code == 200, response.text


def test_anyone_reads_the_arena_models_by_rating_with_display_name_and_vote_count(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    voted_battle(client, arena_challenge["id"], user_headers, admin_headers, battle_worker, "claude")

    # Not signed in.
    assert leaderboard(client, arena_challenge["id"]) == [
        {"arena_model_id": CLAUDE, "display_name": POOL[CLAUDE], "rating": 1016.0, "vote_count": 1},
        {"arena_model_id": GPT, "display_name": POOL[GPT], "rating": 984.0, "vote_count": 1},
    ]


GEMINI = "google/gemini-3-pro"


def test_an_arena_challenge_without_votes_has_an_empty_leaderboard(client, pool, arena_challenge):
    assert leaderboard(client, arena_challenge["id"]) == []


def test_arena_models_with_no_votes_in_the_arena_challenge_are_not_listed(
    client, model_gateway, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    voted_battle(client, arena_challenge["id"], user_headers, admin_headers, battle_worker, "gpt")
    add_to_pool(client, model_gateway, admin_headers, arena_challenge["id"], {GEMINI: "Google: Gemini 3 Pro"})

    listed = [entry["arena_model_id"] for entry in leaderboard(client, arena_challenge["id"])]

    assert listed == [GPT, CLAUDE]


def test_arena_models_removed_from_the_pool_stay_on_the_leaderboard(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    voted_battle(client, arena_challenge["id"], user_headers, admin_headers, battle_worker, "gpt")

    remove_from_pool(client, admin_headers, arena_challenge["id"], GPT)

    assert leaderboard(client, arena_challenge["id"])[0] == {
        "arena_model_id": GPT,
        "display_name": POOL[GPT],
        "rating": 1016.0,
        "vote_count": 1,
    }


def test_an_arena_model_added_back_to_the_pool_keeps_its_rating(
    client, model_gateway, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    voted_battle(client, arena_challenge["id"], user_headers, admin_headers, battle_worker, "gpt")
    remove_from_pool(client, admin_headers, arena_challenge["id"], GPT)
    add_to_pool(client, model_gateway, admin_headers, arena_challenge["id"], {GPT: POOL[GPT]})

    voted_battle(client, arena_challenge["id"], user_headers, admin_headers, battle_worker, "gpt")

    # 1016 beats 984 again (expected 0.546): 1016 -> 1030.53, 984 -> 969.47.
    assert standings(client, arena_challenge["id"]) == {GPT: (1030.53, 2), CLAUDE: (969.47, 2)}


def test_ratings_of_one_arena_challenge_never_appear_on_another_s_leaderboard(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    to_chinese = create_arena_challenge(client, admin_headers, name="Tibetan to Chinese", target_language="zh")
    assert to_chinese.status_code == 201, to_chinese.text
    to_chinese_id = to_chinese.json()["id"]
    voted_battle(client, arena_challenge["id"], user_headers, admin_headers, battle_worker, "gpt")
    voted_battle(client, to_chinese_id, user_headers, admin_headers, battle_worker, "claude")
    voted_battle(client, to_chinese_id, user_headers, admin_headers, battle_worker, "claude")

    to_english = standings(client, arena_challenge["id"])
    to_chinese = standings(client, to_chinese_id)

    assert to_english == {GPT: (1016.0, 1), CLAUDE: (984.0, 1)}
    # Claude beats GPT twice: 1000 -> 1016 -> 1030.53 (expected 0.546 the
    # second time); GPT gives up the same points.
    assert to_chinese == {CLAUDE: (1030.53, 2), GPT: (969.47, 2)}


def test_a_closed_arena_challenge_keeps_its_leaderboard(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    voted_battle(client, arena_challenge["id"], user_headers, admin_headers, battle_worker, "gpt")
    closed = close_arena_challenge(client, admin_headers, arena_challenge["id"])
    assert closed.status_code == 200, closed.text

    assert [e["arena_model_id"] for e in leaderboard(client, arena_challenge["id"])] == [GPT, CLAUDE]


def test_an_unknown_arena_challenge_has_no_leaderboard(client):
    response = client.get("/arena/challenges/00000000-0000-0000-0000-000000000000/leaderboard")

    assert response.status_code == 404, response.text


def test_at_equal_rating_the_arena_model_with_more_votes_comes_first(client, pool, arena_challenge, db):
    # Ratings never drop below 1000, so many Arena Models share it.
    # GPT's display name sorts after Claude's.
    set_rating(db, arena_challenge["id"], CLAUDE, 1000.0, 2)
    set_rating(db, arena_challenge["id"], GPT, 1000.0, 5)

    assert [e["arena_model_id"] for e in leaderboard(client, arena_challenge["id"])] == [GPT, CLAUDE]
