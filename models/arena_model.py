"""Arena Model: an OpenRouter model an admin added to an Arena Challenge's
Arena Model Pool (see GLOSSARY.md and ADR 0004)."""

import datetime

from sqlalchemy import Column, DateTime, ForeignKey, String

from database import Base


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


class ArenaModel(Base):
    """An OpenRouter model that is, or was, in some Arena Challenge's Arena
    Model Pool (``ArenaModelPoolEntry``). Its display name is shared by every
    pool. Never deleted, so every Rating keeps a name."""

    __tablename__ = "arena_model"

    # OpenRouter's model id, e.g. "anthropic/claude-sonnet-4.5". Ratings and
    # Battles store it.
    id = Column(String, primary_key=True)
    display_name = Column(String, nullable=False)
    # The admin who first added it to a pool.
    added_by = Column(String, ForeignKey("user.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=_utc_now)
    updated_at = Column(DateTime, nullable=False, default=_utc_now, onupdate=_utc_now)
