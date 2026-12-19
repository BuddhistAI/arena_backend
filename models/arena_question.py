"""Arena Question: one preset question of an Arena Challenge.

An Arena Challenge with Arena Questions takes no typed input: each Battle
there is given one of them, picked by the server (``service.battles``) so
that every question and every pair of Arena Models is battled about equally
often. An Arena Challenge without any works as before: users type the input
text.

A question that a Battle used cannot be deleted, so Votes always point at the
question they were cast on.
"""

import datetime
import uuid
from typing import Optional, Tuple

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, Integer, PrimaryKeyConstraint, String, UniqueConstraint
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import column_property

from database import Base
from models.arena_challenge import ArenaChallenge

TRANSLATION_LOST_AFTER = datetime.timedelta(minutes=15)
"""A translation asked for this long ago was lost, e.g. to a server restart,
and may be asked for again."""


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
    # The question as uploaded (e.g. in Tibetan), shown to evaluators.
    text = Column(String, nullable=False)
    # Its English translation, which the models are given instead when it is
    # there (``service.question_translation``): drafted by the translation
    # model right after upload, editable by admins. Null until translated.
    text_en = Column(String, nullable=True)
    # The Tibetan translation of a question uploaded in English (Studio
    # challenges, ``service.studio_translation``); null otherwise. The models
    # are then given ``text`` itself, which is already English.
    text_bo = Column(String, nullable=True)
    # Who wrote the translation (``text_en`` or ``text_bo``): the translation
    # model's id, or ``admin`` once an admin edited it.
    translated_by = Column(String, nullable=True)
    # Why the last translation attempt failed; null once it succeeds.
    translation_error = Column(String, nullable=True)
    # When the translation under way was asked for (naive UTC); null when
    # none is. One this old was lost, see ``is_translating``.
    translation_started_at = Column(DateTime, nullable=True)
    # What voters see under the question, from its Studio evaluation's case
    # (``service.platform_evaluations.voter_details``): e.g. {"text_reference":
    # "Madhyamakāvatāra 6.8", "topic": …, "question_type": "debate"}. Never
    # given to the models. Null when it has none.
    details = Column(JSON, nullable=True)
    added_by = Column(String, ForeignKey("user.id", name="fk_arena_question_added_by"), nullable=False)
    # Naive UTC from the clock port.
    added_at = Column(DateTime, nullable=False)

    @property
    def is_translated(self) -> bool:
        """Whether the question is there in both languages."""
        return self.text_en is not None or self.text_bo is not None

    def is_translating(self, now: datetime.datetime) -> bool:
        """Whether a translation is under way, and not lost to a restart."""
        return (
            not self.is_translated
            and self.translation_started_at is not None
            and now - self.translation_started_at < TRANSLATION_LOST_AFTER
        )

    @property
    def for_models(self) -> Tuple[str, Optional[str]]:
        """The text a Battle's models are given, and the question's Tibetan
        version where that text is its English one (else None)."""
        if self.text_en is not None:
            return self.text_en, self.text
        return self.text, self.text_bo


ArenaChallenge.question_count = column_property(
    select(func.count(ArenaQuestion.id))
    .where(ArenaQuestion.arena_challenge_id == ArenaChallenge.id)
    .correlate_except(ArenaQuestion)
    .scalar_subquery()
)
"""How many Arena Questions the Arena Challenge has; 0 means users type the
input text."""
