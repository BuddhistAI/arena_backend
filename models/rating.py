"""Rating: an Arena Model's Elo score within one Arena Challenge (see
GLOSSARY.md, RFC 4), with how many Votes moved it.

A Rating row is created by the first Vote on a Battle between its Arena
Model and another in that Arena Challenge, starting at ``START_RATING``.
Only ``service/rating.py`` changes it. Constraint names do not mention the
Arena Challenge's temporary table name, so they still read right after the
launch migration renames ``arena_challenge_next`` (ticket 12).
"""

import datetime

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, PrimaryKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID

from database import Base

START_RATING = 1000.0
"""Every Arena Model's Rating before its first Vote in an Arena Challenge."""


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


class Rating(Base):
    __tablename__ = "arena_rating"
    __table_args__ = (PrimaryKeyConstraint("arena_challenge_id", "arena_model_id", name="pk_arena_rating"),)

    # Not cascading: an Arena Challenge with Ratings has Battles, and cannot
    # be deleted; Arena Models are never deleted.
    arena_challenge_id = Column(
        UUID(as_uuid=True),
        ForeignKey("arena_challenge_next.id", name="fk_arena_rating_arena_challenge"),
        nullable=False,
    )
    arena_model_id = Column(
        String, ForeignKey("arena_model.id", name="fk_arena_rating_arena_model"), nullable=False
    )
    rating = Column(Float, nullable=False, default=START_RATING)
    vote_count = Column(Integer, nullable=False, default=0)
    # Naive UTC: the time of the last Vote that moved it.
    updated_at = Column(DateTime, nullable=False, default=_utc_now)
