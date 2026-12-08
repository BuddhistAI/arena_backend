"""Arena Challenges of the Zero-shot Arena: create, list, rename, Close and
delete (see GLOSSARY.md, RFC 4).

This module owns the rule that an Arena Challenge's Arena Prompt and languages
never change (ADR 0002): nothing here writes them after ``create``.
"""

import datetime
import uuid
from typing import List, Optional

from sqlalchemy.orm import Session

from models.user import User
from models.zero_shot_arena_challenge import ArenaChallengeStatus, ZeroShotArenaChallenge
from schemas.arena_challenges import ArenaChallengeCreate


def create(db: Session, fields: ArenaChallengeCreate, creator: User, now: datetime.datetime) -> ZeroShotArenaChallenge:
    """Store a new Arena Challenge, Live at once.

    Args:
        db: The session; committed here.
        fields: Name, languages and Arena Prompt.
        creator: The admin creating it.
        now: Its creation time, naive UTC.

    Returns:
        The stored Arena Challenge.
    """
    challenge = ZeroShotArenaChallenge(
        name=fields.name,
        source_language=fields.source_language,
        target_language=fields.target_language,
        prompt=fields.prompt,
        status=ArenaChallengeStatus.LIVE,
        created_by=creator.id,
        created_at=now,
    )
    db.add(challenge)
    db.commit()
    db.refresh(challenge)
    return challenge


def list_all(db: Session) -> List[ZeroShotArenaChallenge]:
    """Every Arena Challenge, Live and Closed, newest first."""
    return db.query(ZeroShotArenaChallenge).order_by(ZeroShotArenaChallenge.created_at.desc()).all()


def get(db: Session, challenge_id: uuid.UUID) -> Optional[ZeroShotArenaChallenge]:
    """The Arena Challenge with this id, or None."""
    return db.get(ZeroShotArenaChallenge, challenge_id)


def rename(db: Session, challenge: ZeroShotArenaChallenge, name: str) -> ZeroShotArenaChallenge:
    """Change the display name, the one thing about an Arena Challenge that
    may change. Its Ratings are unaffected.

    Args:
        db: The session; committed here.
        challenge: The Arena Challenge, Live or Closed.
        name: The new display name.

    Returns:
        The renamed Arena Challenge.
    """
    challenge.name = name
    db.commit()
    db.refresh(challenge)
    return challenge
