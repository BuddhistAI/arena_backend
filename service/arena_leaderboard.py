"""The Arena Leaderboard: an Arena Challenge's Arena Models ordered by Rating
(see GLOSSARY.md, RFC 4).

It is a read of that Arena Challenge's Rating rows. A Rating row exists only
once its Arena Model has a Vote in the Arena Challenge, so Arena Models with
no Votes there are not listed, and there is no minimum number of Votes.
Disabled Arena Models stay listed: their Ratings are history.
"""

import uuid
from dataclasses import dataclass
from typing import List

from sqlalchemy.orm import Session

from models.arena_model import ArenaModel
from models.rating import Rating
from models.zero_shot_arena_challenge import ZeroShotArenaChallenge


class ArenaChallengeNotFound(Exception):
    """No Arena Challenge has this id."""


@dataclass(frozen=True)
class LeaderboardEntry:
    arena_model_id: str
    display_name: str
    rating: float
    vote_count: int


def leaderboard(db: Session, arena_challenge_id: uuid.UUID) -> List[LeaderboardEntry]:
    """The Arena Challenge's rated Arena Models, highest Rating first; ties
    go to the one with more Votes, then by display name.

    Raises:
        ArenaChallengeNotFound.
    """
    if db.get(ZeroShotArenaChallenge, arena_challenge_id) is None:
        raise ArenaChallengeNotFound()
    rows = (
        db.query(Rating, ArenaModel.display_name)
        .join(ArenaModel, ArenaModel.id == Rating.arena_model_id)
        .filter(Rating.arena_challenge_id == arena_challenge_id)
        .order_by(Rating.rating.desc(), Rating.vote_count.desc(), ArenaModel.display_name, ArenaModel.id)
        .all()
    )
    return [
        LeaderboardEntry(
            arena_model_id=rating.arena_model_id,
            display_name=display_name,
            rating=rating.rating,
            vote_count=rating.vote_count,
        )
        for rating, display_name in rows
    ]
