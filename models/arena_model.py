"""Arena Model: an OpenRouter model an admin added to the Arena Model Pool
(see GLOSSARY.md and ADR 0004)."""

import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String

from database import Base


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


class ArenaModel(Base):
    """One model in the Arena Model Pool. Never deleted, so every Rating keeps
    a name; disabling takes it out of new Battles."""

    __tablename__ = "arena_model"

    # OpenRouter's model id, e.g. "anthropic/claude-sonnet-4.5". Ratings and
    # Battles store it.
    id = Column(String, primary_key=True)
    display_name = Column(String, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    added_by = Column(String, ForeignKey("user.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=_utc_now)
    updated_at = Column(DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)
