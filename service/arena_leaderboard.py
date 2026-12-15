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
from models.arena_challenge import ArenaChallenge
from service.arena_challenges import ArenaChallengeNotFound


@dataclass(frozen=True)
class LeaderboardEntry:
    arena_model_id: str
    display_name: str
    rating: float
    vote_count: int
    configuration: dict | None = None


def leaderboard(db: Session, arena_challenge_id: uuid.UUID) -> List[LeaderboardEntry]:
    """The Arena Challenge's rated Arena Models, highest Rating first; ties
    go to the one with more Votes, then by display name.

    Raises:
        ArenaChallengeNotFound.
    """
    if db.get(ArenaChallenge, arena_challenge_id) is None:
        raise ArenaChallengeNotFound()
    rows = (
        db.query(Rating, ArenaModel.display_name)
        .join(ArenaModel, ArenaModel.id == Rating.arena_model_id)
        .filter(Rating.arena_challenge_id == arena_challenge_id)
        .order_by(Rating.rating.desc(), Rating.vote_count.desc(), ArenaModel.display_name, ArenaModel.id)
        .all()
    )
    from models.configuration import Configuration
    configured = db.query(Configuration).filter_by(arena_id=arena_challenge_id).filter(Configuration.settings.isnot(None)).first()
    details = {}
    if configured:
        from service.platform_catalogue import _human_rows
        from types import SimpleNamespace
        entries, _, _ = _human_rows(db, SimpleNamespace(arena_id=arena_challenge_id))
        details = {entry["configuration_id"]: entry for entry in entries}
    return [
        LeaderboardEntry(
            arena_model_id=rating.arena_model_id,
            display_name=display_name,
            rating=rating.rating,
            vote_count=rating.vote_count,
            configuration=details.get(rating.arena_model_id),
        )
        for rating, display_name in rows
    ]
