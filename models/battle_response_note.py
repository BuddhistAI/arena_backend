"""BattleResponseNote: an evaluator's comment on some words of one response.

A Battle has any number of them, all by its starter. They are added while the
Battle is ready, before its models are known. ``Battle.note`` is the separate
note on both responses together.
"""

import enum
import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, PrimaryKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import backref, relationship

from database import Base
from models.battle import Battle
from models.columns import EnumString, one_of


class ResponseVersion(str, enum.Enum):
    """Which text of a response: the model's own, or its translation."""

    ORIGINAL = "original"
    TRANSLATED = "translated"


class BattleResponseNote(Base):
    __tablename__ = "battle_response_note"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_battle_response_note"),
        CheckConstraint("side IN ('a', 'b')", name="ck_battle_response_note_side"),
        CheckConstraint(one_of("version", ResponseVersion), name="ck_battle_response_note_version"),
        CheckConstraint(
            "start_offset >= 0 AND end_offset > start_offset", name="ck_battle_response_note_range"
        ),
        Index("ix_battle_response_note_battle_id", "battle_id"),
    )

    id = Column(UUID(as_uuid=True), default=uuid.uuid4, nullable=False)
    battle_id = Column(
        UUID(as_uuid=True),
        ForeignKey("battle.id", name="fk_battle_response_note_battle", ondelete="CASCADE"),
        nullable=False,
    )
    side = Column(String, nullable=False)
    version = Column(EnumString(ResponseVersion), nullable=False)
    # Where the words are in the stored response (markdown as the model wrote
    # it), in Unicode characters, end excluded. A response never changes once
    # its Battle is ready, so these stay right.
    start_offset = Column(Integer, nullable=False)
    end_offset = Column(Integer, nullable=False)
    # Those words, copied from the stored response.
    quote = Column(String, nullable=False)
    comment = Column(String, nullable=False)
    # The comment as it was when the Battle was voted on or skipped, where it
    # was changed afterwards (the Vote reveals the models); null otherwise.
    comment_before_edit = Column(String, nullable=True)
    # Naive UTC from the clock port.
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    battle = relationship(
        Battle,
        backref=backref(
            "response_notes",
            cascade="all, delete-orphan",
            passive_deletes=True,
            order_by="(BattleResponseNote.side, BattleResponseNote.start_offset, BattleResponseNote.created_at)",
        ),
    )
