"""The Rating module: a Vote moves its two Arena Models' Ratings in the
Battle's Arena Challenge (see GLOSSARY.md, RFC 4).

The Elo calculation is the template Arena's, kept unchanged: K 32, ``both_worst``
scored as both losing against an expected 0.7, Ratings never below the start
Rating of 1,000, rounded to two decimals.
"""

import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from models.battle import Battle, VoteResult
from models.rating import START_RATING, Rating

K_FACTOR = 32
"""How far one Vote can move a Rating."""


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
    rating_a.rating, rating_b.rating = new_ratings(rating_a.rating, rating_b.rating, battle.result)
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


def new_ratings(rating_a: float, rating_b: float, result: VoteResult) -> tuple[float, float]:
    """Model A's and Model B's Ratings after a Vote of ``result``.

    Raises:
        ValueError: ``result`` is not a Vote result.
    """
    if result == VoteResult.A:
        return _elo(rating_a, rating_b, outcome="win")
    if result == VoteResult.B:
        new_rating_b, new_rating_a = _elo(rating_b, rating_a, outcome="win")
        return new_rating_a, new_rating_b
    if result == VoteResult.DRAW:
        return _elo(rating_a, rating_b, outcome="draw")
    if result == VoteResult.BOTH_WORST:
        return _elo(rating_a, rating_b, outcome="both_worst")
    raise ValueError(f"Invalid result: {result}")


def _elo(rating_1: float, rating_2: float, outcome: str) -> tuple[float, float]:
    """Two Arena Models' new Ratings after one Vote between them.

    Args:
        rating_1: The first Arena Model's Rating.
        rating_2: The second Arena Model's Rating.
        outcome: "win" (the first is better), "draw", or "both_worst".

    Returns:
        Their new Ratings, in the same order.
    """
    expected_1 = 1 / (1 + 10 ** ((rating_2 - rating_1) / 400))
    expected_2 = 1 / (1 + 10 ** ((rating_1 - rating_2) / 400))

    if outcome == "win":
        actual_1, actual_2 = 1.0, 0.0
    elif outcome == "draw":
        actual_1, actual_2 = 0.5, 0.5
    elif outcome == "both_worst":
        # Both lose Rating, as if each had been expected to do well (0.7).
        actual_1, actual_2 = 0.0, 0.0
        expected_1, expected_2 = 0.7, 0.7
    else:
        raise ValueError(f"Invalid outcome: {outcome}. Must be 'win', 'draw', or 'both_worst'")

    new_rating_1 = max(START_RATING, rating_1 + K_FACTOR * (actual_1 - expected_1))
    new_rating_2 = max(START_RATING, rating_2 + K_FACTOR * (actual_2 - expected_2))
    return round(new_rating_1, 2), round(new_rating_2, 2)
