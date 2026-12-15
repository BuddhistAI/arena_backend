"""The Zero-shot Arena's Arena Challenge (see GLOSSARY.md, RFC 4).

Before launch this table was ``arena_challenge_next``, beside the template
Arena's own ``arena_challenge``; the launch migration dropped that one and
renamed this one (ADR 0003).
"""

import enum
import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    false,
)
from sqlalchemy.dialects.postgresql import UUID

from database import Base
from models.columns import EnumString, one_of


class ArenaChallengeStatus(str, enum.Enum):
    """Live accepts new Battles; Closed is final and only shows its Arena
    Leaderboard."""

    LIVE = "live"
    CLOSED = "closed"


class ArenaChallengeType(str, enum.Enum):
    """What the models do with a Battle's input text: translate it from the
    source language into the target language, or answer it as a question
    (asked in the source language, answered in the target language, which may
    be the same). Battles, Votes and Ratings work the same for both."""

    TRANSLATION = "translation"
    QUESTION_ANSWER = "question_answer"


class ArenaChallengeAccess(str, enum.Enum):
    """Who may start Battles: anyone signed in (``open``, as every Arena
    Challenge before this field), or only its Arena Evaluators and admins
    (``evaluators``). Unlike the type, it can change at any time; Votes
    already cast keep counting either way."""

    OPEN = "open"
    EVALUATORS = "evaluators"


class ArenaChallenge(Base):
    """One task (translation or question answering) in one language pair with
    one Arena Prompt, where people compare two anonymous Arena Models'
    outputs. The type, the Arena Prompt and the languages never change once it
    is created (ADR 0002)."""

    __tablename__ = "arena_challenge"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_arena_challenge"),
        CheckConstraint(one_of("status", ArenaChallengeStatus), name="ck_arena_challenge_status"),
        CheckConstraint(one_of("type", ArenaChallengeType), name="ck_arena_challenge_type"),
        CheckConstraint(one_of("access", ArenaChallengeAccess), name="ck_arena_challenge_access"),
        Index("ix_arena_challenge_created_by", "created_by"),
    )

    id = Column(UUID(as_uuid=True), default=uuid.uuid4, nullable=False)
    name = Column(String, nullable=False)
    type = Column(
        EnumString(ArenaChallengeType),
        nullable=False,
        default=ArenaChallengeType.TRANSLATION,
        server_default=ArenaChallengeType.TRANSLATION.value,
    )
    source_language = Column(String, nullable=False)
    target_language = Column(String, nullable=False)
    prompt = Column(String, nullable=False)
    # A short line for the Human Eval card, e.g. "Emptiness, dependent
    # origination and the two truths." Optional, and unlike the prompt it
    # can change at any time.
    description = Column(String, nullable=True)
    # Set when the Arena Prompt was imported from a skill folder on GitHub
    # (``service.arena_skills``): where it came from, pinned to one commit,
    # its files and the private object storage key of their snapshot. Never
    # changes, like the prompt it made (ADR 0002). None for a written prompt.
    skill_source = Column(JSON, nullable=True)
    # Whether its Battles' models may run the skill's scripts in the sandbox
    # (``service.script_tool``). Never changes either: Ratings earned with
    # and without scripts cannot be compared.
    scripts_enabled = Column(Boolean, nullable=False, default=False, server_default=false())
    status = Column(EnumString(ArenaChallengeStatus), nullable=False, default=ArenaChallengeStatus.LIVE)
    access = Column(
        EnumString(ArenaChallengeAccess),
        nullable=False,
        default=ArenaChallengeAccess.OPEN,
        server_default=ArenaChallengeAccess.OPEN.value,
    )
    created_by = Column(
        String, ForeignKey("user.id", name="fk_arena_challenge_created_by"), nullable=False
    )
    # Naive UTC from the clock port, like the arena's other timestamps.
    created_at = Column(DateTime, nullable=False)
    closed_at = Column(DateTime, nullable=True)
