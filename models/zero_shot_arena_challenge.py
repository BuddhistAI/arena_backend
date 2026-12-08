"""The Zero-shot Arena's Arena Challenge (see GLOSSARY.md, RFC 4).

Until launch the template Arena's ``ArenaChallenge`` and its ``arena_challenge``
table still exist, so this one is ``ZeroShotArenaChallenge`` on the temporary
table ``arena_challenge_next``. The launch migration (ticket 12) drops the old
table and renames this one to ``arena_challenge``. Constraints and indexes are
named without the temporary name, so they read right after the rename.
"""

import enum
import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, PrimaryKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID

from database import Base
from models.columns import EnumString, one_of


class ArenaChallengeStatus(str, enum.Enum):
    """Live accepts new Battles; Closed is final and only shows its Arena
    Leaderboard."""

    LIVE = "live"
    CLOSED = "closed"


class ZeroShotArenaChallenge(Base):
    """One language pair with one Arena Prompt, where people compare two
    anonymous Arena Models' translations. The Arena Prompt and the languages
    never change once it is created (ADR 0002)."""

    __tablename__ = "arena_challenge_next"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_arena_challenge"),
        CheckConstraint(one_of("status", ArenaChallengeStatus), name="ck_arena_challenge_status"),
        Index("ix_arena_challenge_created_by", "created_by"),
    )

    id = Column(UUID(as_uuid=True), default=uuid.uuid4, nullable=False)
    name = Column(String, nullable=False)
    source_language = Column(String, nullable=False)
    target_language = Column(String, nullable=False)
    prompt = Column(String, nullable=False)
    status = Column(EnumString(ArenaChallengeStatus), nullable=False, default=ArenaChallengeStatus.LIVE)
    created_by = Column(
        String, ForeignKey("user.id", name="fk_arena_challenge_created_by"), nullable=False
    )
    # Naive UTC from the clock port, like the arena's other timestamps.
    created_at = Column(DateTime, nullable=False)
    closed_at = Column(DateTime, nullable=True)
