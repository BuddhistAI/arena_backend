"""Arena Model Pool: which Arena Models one Arena Challenge's Battles draw
from (see GLOSSARY.md and ADR 0004). Each Arena Challenge has its own."""

from sqlalchemy import Column, DateTime, ForeignKey, PrimaryKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID

from database import Base


class ArenaModelPoolEntry(Base):
    """One Arena Model in one Arena Challenge's Arena Model Pool. Removing it
    deletes the row; the Arena Model and its Rating there stay."""

    __tablename__ = "arena_model_pool"
    __table_args__ = (PrimaryKeyConstraint("arena_challenge_id", "arena_model_id", name="pk_arena_model_pool"),)

    # Cascades, so deleting an Arena Challenge without Battles takes its
    # pool with it. Arena Models are never deleted, so that FK does not.
    arena_challenge_id = Column(
        UUID(as_uuid=True),
        ForeignKey("arena_challenge.id", name="fk_arena_model_pool_arena_challenge", ondelete="CASCADE"),
        nullable=False,
    )
    arena_model_id = Column(
        String, ForeignKey("arena_model.id", name="fk_arena_model_pool_arena_model"), nullable=False
    )
    added_by = Column(String, ForeignKey("user.id", name="fk_arena_model_pool_added_by"), nullable=False)
    # Naive UTC from the clock port.
    added_at = Column(DateTime, nullable=False)
