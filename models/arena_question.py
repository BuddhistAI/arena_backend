"""Arena Question: one preset question of an Arena Challenge.

An Arena Challenge with Arena Questions takes no typed input: each Battle
there is given one of them, picked by the server (``service.battles``) so
that every question and every pair of Arena Models is battled about equally
often. An Arena Challenge without any works as before: users type the input
text.

A question that a Battle used cannot be deleted, so Votes always point at the
question they were cast on.
"""

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, PrimaryKeyConstraint, String, UniqueConstraint
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import column_property

from database import Base
from models.arena_challenge import ArenaChallenge


class ArenaQuestion(Base):
    __tablename__ = "arena_question"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_arena_question"),
        UniqueConstraint("arena_challenge_id", "number", name="uq_arena_question_number"),
        Index("ix_arena_question_arena_challenge_id", "arena_challenge_id"),
    )

    id = Column(UUID(as_uuid=True), default=uuid.uuid4, nullable=False)
    # Cascades, so deleting an Arena Challenge without Battles takes its
    # questions with it.
    arena_challenge_id = Column(
        UUID(as_uuid=True),
        ForeignKey("arena_challenge.id", name="fk_arena_question_arena_challenge", ondelete="CASCADE"),
        nullable=False,
    )
    # 1, 2, 3… in the order the questions were added; never reused, so a
    # deleted question leaves a gap rather than renumbering the others.
    number = Column(Integer, nullable=False)
    # Given to the models exactly as written.
    text = Column(String, nullable=False)
    added_by = Column(String, ForeignKey("user.id", name="fk_arena_question_added_by"), nullable=False)
    # Naive UTC from the clock port.
    added_at = Column(DateTime, nullable=False)


ArenaChallenge.question_count = column_property(
    select(func.count(ArenaQuestion.id))
    .where(ArenaQuestion.arena_challenge_id == ArenaChallenge.id)
    .correlate_except(ArenaQuestion)
    .scalar_subquery()
)
"""How many Arena Questions the Arena Challenge has; 0 means users type the
input text."""
