"""Arena Challenges of the Zero-shot Arena: create, list, rename, Close,
delete, and Try prompt (see GLOSSARY.md, RFC 4).

This module owns the rule that an Arena Challenge's Arena Prompt and languages
never change (ADR 0002): nothing here writes them after ``create``.
"""

import datetime
import uuid
from typing import List, Optional

from psycopg2.errors import ForeignKeyViolation
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.user import User
from models.zero_shot_arena_challenge import ArenaChallengeStatus, ZeroShotArenaChallenge
from ports.model_gateway import GENERATION_SETTINGS, Completion, ModelGateway
from schemas.arena_challenges import ArenaChallengeCreate


class AlreadyClosed(Exception):
    """The Arena Challenge is Closed already; Closing is final."""


class HasBattles(Exception):
    """The Arena Challenge has Battles, so deleting it would lose Votes and
    Ratings."""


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


def close(db: Session, challenge: ZeroShotArenaChallenge, now: datetime.datetime) -> ZeroShotArenaChallenge:
    """Close a Live Arena Challenge for good: no new Battles, its Arena
    Leaderboard stays. Nothing reopens it.

    Args:
        db: The session; committed here.
        challenge: The Arena Challenge to Close.
        now: The closing time, naive UTC.

    Returns:
        The Closed Arena Challenge.

    Raises:
        AlreadyClosed: It was Closed before; its closing time is kept.
    """
    # Locked so that two Closes at once cannot both set the closing time.
    db.refresh(challenge, with_for_update=True)
    if challenge.status is ArenaChallengeStatus.CLOSED:
        db.rollback()
        raise AlreadyClosed()
    challenge.status = ArenaChallengeStatus.CLOSED
    challenge.closed_at = now
    db.commit()
    db.refresh(challenge)
    return challenge


def delete(db: Session, challenge: ZeroShotArenaChallenge) -> None:
    """Delete an Arena Challenge that has no Battles yet, e.g. one with a typo
    in its Arena Prompt.

    The database decides whether it has Battles: Battles (and Ratings)
    reference their Arena Challenge with a foreign key that does not cascade,
    so the delete fails while any exist, even one started a moment ago.

    Args:
        db: The session; committed here, or rolled back on refusal.
        challenge: The Arena Challenge to delete.

    Raises:
        HasBattles: A Battle (or anything else) still references it.
    """
    db.delete(challenge)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if isinstance(exc.orig, ForeignKeyViolation):
            raise HasBattles() from exc
        raise


def try_prompt(gateway: ModelGateway, model_id: str, prompt: str, text: str) -> Completion:
    """Run a draft Arena Prompt once on ``model_id`` with sample ``text``,
    exactly as a Battle side would run it. Stores nothing, counts toward no
    limit and moves no Rating.

    Raises:
        ModelGatewayTimeout: The model did not answer in time.
        ModelGatewayError: The call failed.
    """
    return gateway.complete(model_id, system=prompt, user=text, settings=GENERATION_SETTINGS)
