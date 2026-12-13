"""Voting on a Battle: its starter says "A is better", "B is better", "Tie"
or "Both bad", once, while it is ready. The Vote reveals the two Arena Models
and moves their Ratings in the Arena Challenge with the Elo calculation (see
service/rating.py and test_rating.py for its K schedule).
"""

import threading
import time
import uuid

import pytest
from sqlalchemy import text

from models.rating import Rating
from test_arena_challenges import arena_challenge  # noqa: F401
from test_battle_start import (  # noqa: F401  (pool is a fixture)
    POOL,
    TEXT,
    add_to_pool,
    pool,
    read_battle,
    remove_from_pool,
    start_battle,
)


def ready_battle(client, headers, arena_challenge_id, battle_worker):
    """A Battle started by ``headers``' user and generated: ready to vote."""
    started = start_battle(client, headers, arena_challenge_id)
    assert started.status_code == 202, started.text
    battle_worker.drain()
    return started.json()["id"]


def vote(client, headers, battle_id, result):
    return client.post(f"/arena/battles/{battle_id}/vote", json={"result": result}, headers=headers)


GPT, CLAUDE = "openai/gpt-5", "anthropic/claude-sonnet-4.5"


def vote_for(client, headers, admin_headers, battle_id, choice):
    """Vote ``choice`` ("gpt", "claude", "draw" or "both_worst") on a Battle
    between GPT and Claude, whichever side each was drawn on."""
    battle = read_battle(client, admin_headers, battle_id)
    side = {battle["model_a"]["id"]: "a", battle["model_b"]["id"]: "b"}
    result = {"gpt": side[GPT], "claude": side[CLAUDE]}.get(choice, choice)
    return vote(client, headers, battle_id, result)


def ratings(db, arena_challenge_id):
    """{Arena Model id: (Rating, Vote count)} in the Arena Challenge, read
    from the table."""
    db.expire_all()
    rows = db.query(Rating).filter(Rating.arena_challenge_id == uuid.UUID(arena_challenge_id))
    return {row.arena_model_id: (row.rating, row.vote_count) for row in rows}


def set_rating(db, arena_challenge_id, arena_model_id, rating, vote_count):
    db.add(
        Rating(
            arena_challenge_id=uuid.UUID(arena_challenge_id),
            arena_model_id=arena_model_id,
            rating=rating,
            vote_count=vote_count,
        )
    )
    db.commit()


def test_the_starter_votes_and_learns_which_model_was_a_and_which_was_b(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    models = read_battle(client, admin_headers, battle_id)

    response = vote(client, user_headers, battle_id, "a")

    assert response.status_code == 200, response.text
    voted = response.json()
    assert voted["status"] == "voted"
    assert voted["result"] == "a"
    assert voted["model_a"] == models["model_a"]
    assert voted["model_b"] == models["model_b"]
    assert {voted["model_a"]["display_name"], voted["model_b"]["display_name"]} == set(POOL.values())


def test_the_vote_answer_shows_no_rating_or_rating_change(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)

    response = vote_for(client, user_headers, admin_headers, battle_id, "gpt")

    assert response.status_code == 200, response.text
    assert "rating" not in response.text.lower()
    # GPT went from 1000 to 1016.
    assert "1016" not in response.text and "16.0" not in response.text


def test_after_voting_the_starter_reads_the_battle_with_its_models(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    models = read_battle(client, admin_headers, battle_id)
    vote(client, user_headers, battle_id, "draw")

    battle = read_battle(client, user_headers, battle_id)

    assert battle["status"] == "voted"
    assert battle["result"] == "draw"
    assert battle["voted_at"] is not None
    assert (battle["model_a"], battle["model_b"]) == (models["model_a"], models["model_b"])
    assert battle["output_a"] == models["output_a"] and battle["output_b"] == models["output_b"]


def test_only_the_starter_can_vote(client, pool, arena_challenge, make_user, headers_for, admin_headers, battle_worker):
    starter, someone_else = make_user(), make_user()
    battle_id = ready_battle(client, headers_for(starter), arena_challenge["id"], battle_worker)

    # Someone else's Battle is not even known to exist; an admin can read it
    # but did not see it as its starter did, so cannot vote on it.
    assert vote(client, headers_for(someone_else), battle_id, "a").status_code == 404
    assert vote(client, admin_headers, battle_id, "a").status_code == 403
    assert vote(client, {}, battle_id, "a").status_code == 401

    assert read_battle(client, headers_for(starter), battle_id)["status"] == "ready"
    assert vote(client, headers_for(starter), battle_id, "b").status_code == 200


def test_a_battle_takes_one_vote(client, pool, arena_challenge, user_headers, battle_worker):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    vote(client, user_headers, battle_id, "a")

    response = vote(client, user_headers, battle_id, "b")

    assert response.status_code == 409, response.text
    assert read_battle(client, user_headers, battle_id)["result"] == "a"


def test_a_generating_battle_cannot_be_voted_on(client, pool, arena_challenge, user_headers):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    response = vote(client, user_headers, battle_id, "draw")

    assert response.status_code == 409, response.text
    assert read_battle(client, user_headers, battle_id)["status"] == "generating"


def test_a_vote_must_be_one_of_the_four_results(client, pool, arena_challenge, user_headers, battle_worker):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)

    assert vote(client, user_headers, battle_id, "skip").status_code == 422
    assert read_battle(client, user_headers, battle_id)["status"] == "ready"


def test_voting_on_an_unknown_battle_answers_404(client, user_headers):
    response = vote(client, user_headers, "00000000-0000-0000-0000-000000000000", "a")

    assert response.status_code == 404, response.text


def test_a_first_vote_creates_both_ratings_at_1000_and_moves_them(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)

    vote_for(client, user_headers, admin_headers, battle_id, "gpt")

    # 1000 vs 1000 at K 32: the winner gains 16 and the loser gives them up.
    assert ratings(db, arena_challenge["id"]) == {GPT: (1016.0, 1), CLAUDE: (984.0, 1)}


# GPT at 1200 and Claude at 1100: GPT is expected to score 0.640065.
@pytest.mark.parametrize(
    "choice, expected",
    [
        ("gpt", {GPT: (1211.52, 6), CLAUDE: (1088.48, 4)}),
        ("claude", {GPT: (1179.52, 6), CLAUDE: (1120.48, 4)}),
        ("draw", {GPT: (1195.52, 6), CLAUDE: (1104.48, 4)}),
        # Both bad: both lose as if they had been expected to score 0.7.
        ("both_worst", {GPT: (1177.6, 6), CLAUDE: (1077.6, 4)}),
    ],
)
def test_each_vote_moves_both_ratings_by_the_elo_calculation_and_counts_once(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db, choice, expected
):
    set_rating(db, arena_challenge["id"], GPT, 1200.0, 5)
    set_rating(db, arena_challenge["id"], CLAUDE, 1100.0, 3)
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)

    response = vote_for(client, user_headers, admin_headers, battle_id, choice)

    assert response.status_code == 200, response.text
    assert ratings(db, arena_challenge["id"]) == expected


def test_ratings_can_fall_below_1000(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db
):
    set_rating(db, arena_challenge["id"], GPT, 1010.0, 1)
    set_rating(db, arena_challenge["id"], CLAUDE, 1000.0, 1)
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)

    vote_for(client, user_headers, admin_headers, battle_id, "both_worst")

    # Both bad: each loses 32 * 0.7 = 22.4, with no floor at 1000.
    assert ratings(db, arena_challenge["id"]) == {GPT: (987.6, 2), CLAUDE: (977.6, 2)}


def test_each_arena_model_moves_by_the_k_of_its_own_vote_count(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db
):
    set_rating(db, arena_challenge["id"], GPT, 1000.0, 150)  # settled: K 4
    set_rating(db, arena_challenge["id"], CLAUDE, 1000.0, 10)  # new: K 32
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)

    vote_for(client, user_headers, admin_headers, battle_id, "gpt")

    assert ratings(db, arena_challenge["id"]) == {GPT: (1002.0, 151), CLAUDE: (984.0, 11)}


def test_a_refused_vote_moves_no_rating(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    vote_for(client, user_headers, admin_headers, battle_id, "gpt")

    vote_for(client, user_headers, admin_headers, battle_id, "gpt")
    vote(client, admin_headers, battle_id, "a")

    assert ratings(db, arena_challenge["id"]) == {GPT: (1016.0, 1), CLAUDE: (984.0, 1)}


GEMINI = "google/gemini-3-pro"


def _wait_until_waiting_on_a_lock(db, sessions, timeout=5.0):
    deadline = time.monotonic() + timeout
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    while time.monotonic() < deadline:
        with db.get_bind().connect() as conn:
            if conn.execute(query).scalar() >= sessions:
                return
        time.sleep(0.02)
    raise AssertionError(f"{sessions} sessions never waited on a lock")


def test_two_votes_at_once_that_share_an_arena_model_both_count(
    client, pool, arena_challenge, make_user, headers_for, admin_headers, model_gateway, battle_worker, db
):
    set_rating(db, arena_challenge["id"], GPT, 1100.0, 4)
    first, second = make_user(), make_user()
    gpt_vs_claude = ready_battle(client, headers_for(first), arena_challenge["id"], battle_worker)
    add_to_pool(client, model_gateway, admin_headers, arena_challenge["id"], {GEMINI: "Google: Gemini 3 Pro"})
    remove_from_pool(client, admin_headers, arena_challenge["id"], CLAUDE)
    gpt_vs_gemini = ready_battle(client, headers_for(second), arena_challenge["id"], battle_worker)
    gpt_wins = {}
    for battle_id in (gpt_vs_claude, gpt_vs_gemini):
        battle = read_battle(client, admin_headers, battle_id)
        gpt_wins[battle_id] = "a" if battle["model_a"]["id"] == GPT else "b"

    # Hold GPT's Rating while both Votes arrive, so they run at the same time.
    db.query(Rating).filter(Rating.arena_model_id == GPT).with_for_update().one()
    answers = {}

    def cast(user, battle_id):
        answers[battle_id] = vote(client, headers_for(user), battle_id, gpt_wins[battle_id]).status_code

    voters = [
        threading.Thread(target=cast, args=(first, gpt_vs_claude)),
        threading.Thread(target=cast, args=(second, gpt_vs_gemini)),
    ]
    for voter in voters:
        voter.start()
    _wait_until_waiting_on_a_lock(db, 2)
    db.rollback()
    for voter in voters:
        voter.join(timeout=5)

    assert answers == {gpt_vs_claude: 200, gpt_vs_gemini: 200}
    # GPT beats one 1000 then the other, in either order: 1100 -> 1111.52
    # -> 1122.55. Had one Vote overwritten the other, GPT would be at 1111.52.
    # The first loser drops to 988.48, the second (against a stronger GPT)
    # to 988.97; which is which depends on which Vote went first.
    after = ratings(db, arena_challenge["id"])
    assert after[GPT] == (1122.55, 6)
    assert {after[CLAUDE], after[GEMINI]} == {(988.48, 1), (988.97, 1)}


def test_a_vote_counts_when_one_of_its_arena_models_was_removed_from_the_pool_meanwhile(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    remove_from_pool(client, admin_headers, arena_challenge["id"], GPT)

    response = vote_for(client, user_headers, admin_headers, battle_id, "gpt")

    assert response.status_code == 200, response.text
    assert ratings(db, arena_challenge["id"]) == {GPT: (1016.0, 1), CLAUDE: (984.0, 1)}


def test_a_vote_counts_when_the_arena_challenge_was_closed_meanwhile(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    closed = client.post(f"/arena/challenges/{arena_challenge['id']}/close", headers=admin_headers)
    assert closed.status_code == 200, closed.text

    response = vote_for(client, user_headers, admin_headers, battle_id, "claude")

    assert response.status_code == 200, response.text
    assert ratings(db, arena_challenge["id"]) == {GPT: (984.0, 1), CLAUDE: (1016.0, 1)}


def test_an_arena_challenge_with_voted_battles_cannot_be_deleted(
    client, pool, arena_challenge, user_headers, admin_headers, battle_worker, db
):
    battle_id = ready_battle(client, user_headers, arena_challenge["id"], battle_worker)
    vote(client, user_headers, battle_id, "a")

    response = client.delete(f"/arena/challenges/{arena_challenge['id']}", headers=admin_headers)

    assert response.status_code == 409, response.text
    assert [c["id"] for c in client.get("/arena/challenges").json()] == [arena_challenge["id"]]
    assert read_battle(client, user_headers, battle_id)["status"] == "voted"
    assert len(ratings(db, arena_challenge["id"])) == 2
