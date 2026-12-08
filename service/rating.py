"""The Rating module: a Vote moves its two Arena Models' Ratings in the
Battle's Arena Challenge (see GLOSSARY.md, RFC 4).

The Elo calculation is the template Arena's, copied unchanged from
``routers/translate_v2.py`` (which ticket 12 deletes): K 32, ``both_worst``
scored as both losing against an expected 0.7, floor 1,000, rounded to two
decimals. Ratings start at 1,000.
"""

import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from models.battle import Battle, VoteResult
from models.rating import START_RATING, Rating


def apply_vote(db: Session, battle: Battle, now: datetime.datetime) -> None:
    """Move the Ratings of ``battle``'s two Arena Models by its result and add
    one to each Vote count, creating either Rating at 1,000 on its first Vote.

    Runs in the caller's transaction (the Vote's) and does not commit. Both
    Rating rows stay locked until that transaction ends, so two Votes at once
    that share an Arena Model are applied one after the other.

    Args:
        db: The Vote's session.
        battle: The voted Battle; its ``result`` is set.
        now: The vote time, naive UTC.
    """
    rating_a, rating_b = _locked_ratings(db, battle.arena_challenge_id, battle.model_a, battle.model_b, now)
    rating_a.rating, rating_b.rating = get_new_rating_for_both_challengers(
        rating_a.rating, rating_b.rating, battle.result
    )
    for rating in (rating_a, rating_b):
        rating.vote_count += 1
        rating.updated_at = now


def _locked_ratings(db, arena_challenge_id, model_a, model_b, now):
    """Model A's and Model B's Ratings, created at 1,000 if missing, locked.

    Rows are created and locked in model id order, so two Votes sharing both
    Arena Models never wait on each other in a cycle."""
    model_ids = sorted((model_a, model_b))
    db.execute(
        insert(Rating)
        .values(
            [
                dict(
                    arena_challenge_id=arena_challenge_id,
                    arena_model_id=model_id,
                    rating=START_RATING,
                    vote_count=0,
                    updated_at=now,
                )
                for model_id in model_ids
            ]
        )
        .on_conflict_do_nothing(index_elements=["arena_challenge_id", "arena_model_id"])
    )
    rows = (
        db.query(Rating)
        .filter(Rating.arena_challenge_id == arena_challenge_id, Rating.arena_model_id.in_(model_ids))
        .order_by(Rating.arena_model_id)
        .with_for_update()
        .populate_existing()
        .all()
    )
    by_model = {row.arena_model_id: row for row in rows}
    return by_model[model_a], by_model[model_b]


def get_new_rating_for_both_challengers(challenger_1_score: float, challenger_2_score: float, result: VoteResult):
    """Model A's and Model B's new Ratings after a Vote of ``result``.

    The template Arena's function, taking ``VoteResult`` instead of its
    ``ResultType`` (same values) and raising ``ValueError`` instead of an HTTP
    400."""
    # Update ELO ratings based on battle result
    if result == VoteResult.A:
        # Challenger 1 wins
        new_rating_1, new_rating_2 = calculate_elo_rating(challenger_1_score, challenger_2_score, result="win")
    elif result == VoteResult.B:
        # Challenger 2 wins
        new_rating_2, new_rating_1 = calculate_elo_rating(challenger_2_score, challenger_1_score, result="win")
    elif result == VoteResult.DRAW:
        # Draw
        new_rating_1, new_rating_2 = calculate_elo_rating(challenger_1_score, challenger_2_score, result="draw")
    elif result == VoteResult.BOTH_WORST:
        # Both performed worst - special case where both lose rating
        new_rating_1, new_rating_2 = calculate_elo_rating(challenger_1_score, challenger_2_score, result="both_worst")
    else:
        raise ValueError(f"Invalid result: {result}")

    return new_rating_1, new_rating_2


def calculate_elo_rating(rating_a: float, rating_b: float, result: str, k_factor: int = 32) -> tuple[float, float]:
    """
    Calculate new ELO ratings for two players based on battle result.

    Args:
        rating_a (float): Current ELO rating of player A
        rating_b (float): Current ELO rating of player B
        result (str): Battle result - "win" (A wins), "draw", or "both_worst"
        k_factor (int): K-factor for ELO calculation (default: 32)

    Returns:
        tuple[float, float]: New ratings for player A and player B
    """
    # Calculate expected scores
    expected_a = 1 / (1 + 10 ** ((rating_b - rating_a) / 400))
    expected_b = 1 / (1 + 10 ** ((rating_a - rating_b) / 400))

    # Determine actual scores based on result
    if result == "win":
        # Player A wins
        actual_a = 1.0
        actual_b = 0.0
    elif result == "draw":
        # Draw
        actual_a = 0.5
        actual_b = 0.5
    elif result == "both_worst":
        # Both performed worst - both lose rating as if they lost to a stronger opponent
        # This is a special case where both players are penalized
        actual_a = 0.0
        actual_b = 0.0
        # Adjust expected scores to make the penalty more significant
        expected_a = 0.7  # Assume they were expected to do better
        expected_b = 0.7
    else:
        raise ValueError(f"Invalid result: {result}. Must be 'win', 'draw', or 'both_worst'")

    # Calculate new ratings
    new_rating_a = rating_a + k_factor * (actual_a - expected_a)
    new_rating_b = rating_b + k_factor * (actual_b - expected_b)

    # Ensure ratings don't go below a minimum threshold (e.g., 1000)
    new_rating_a = max(1000, new_rating_a)
    new_rating_b = max(1000, new_rating_b)

    return round(new_rating_a, 2), round(new_rating_b, 2)
