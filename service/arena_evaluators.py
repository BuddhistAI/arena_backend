"""Arena Evaluators: who may start Battles in an Arena Challenge whose access
is ``evaluators`` (see ``models.arena_challenge_evaluator``).

An admin adds a signed-up user by username or email, removes them, and
switches the Arena Challenge's access between ``open`` and ``evaluators``.
``may_battle`` is the one rule the rest of the Arena asks: anyone may battle
in an ``open`` Arena Challenge; in an ``evaluators`` one, only its Arena
Evaluators and admins.
"""

import datetime
import uuid
from dataclasses import dataclass
from typing import Iterable, List, Optional, Set

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.arena_challenge import ArenaChallenge, ArenaChallengeAccess, ArenaChallengeStatus
from models.arena_challenge_evaluator import ArenaChallengeEvaluator
from models.battle import Battle, BattleStatus
from models.user import ADMIN_ROLE, User


class EvaluatorsOfClosedArenaChallenge(Exception):
    """The Arena Challenge is Closed, so its access and evaluators cannot
    change."""


class UserNotFound(Exception):
    """No signed-up user has this username or email."""


class AlreadyEvaluator(Exception):
    """The user is an Arena Evaluator of this Arena Challenge already."""


class NotAnEvaluator(Exception):
    """The user is not an Arena Evaluator of this Arena Challenge."""


@dataclass(frozen=True)
class Evaluator:
    """One Arena Evaluator of an Arena Challenge, with how many Votes they
    have cast there."""

    user: User
    added_by: str
    added_at: datetime.datetime
    votes: int


def may_battle(db: Session, arena_challenge: ArenaChallenge, user: Optional[User]) -> bool:
    """Whether ``user`` may start Battles in ``arena_challenge`` as far as its
    access goes (it must still be Live, and the user signed in, to start
    one). Anyone may in an ``open`` one; in an ``evaluators`` one, only its
    Arena Evaluators and admins."""
    from service import platform_access
    evaluation = platform_access.for_arena(db, arena_challenge.id)
    if evaluation is not None:
        # Native evaluations have one authoritative reviewer list. Historical
        # arena evaluator copies must not grant or revoke native participation.
        return "human" in evaluation.methods and platform_access.participates(db, evaluation, user)
    if arena_challenge.access is not ArenaChallengeAccess.EVALUATORS:
        return True
    if user is None:
        return False
    if user.role == ADMIN_ROLE:
        return True
    return _is_evaluator(db, arena_challenge.id, user.id)


def evaluating(db: Session, user: Optional[User]) -> Set[uuid.UUID]:
    """The ids of the Arena Challenges ``user`` is an Arena Evaluator of, in
    one query, for listing every Arena Challenge with ``may_battle``."""
    if user is None:
        return set()
    rows = db.query(ArenaChallengeEvaluator.arena_challenge_id).filter(ArenaChallengeEvaluator.user_id == user.id)
    return {arena_challenge_id for (arena_challenge_id,) in rows}


def may_battle_in(arena_challenge: ArenaChallenge, user: Optional[User], evaluator_of: Iterable[uuid.UUID]) -> bool:
    """``may_battle`` without a query, given ``evaluating(db, user)``."""
    if arena_challenge.access is not ArenaChallengeAccess.EVALUATORS:
        return True
    if user is None:
        return False
    return user.role == ADMIN_ROLE or arena_challenge.id in set(evaluator_of)


def _is_evaluator(db: Session, arena_challenge_id: uuid.UUID, user_id: str) -> bool:
    return db.get(ArenaChallengeEvaluator, (arena_challenge_id, user_id)) is not None


def list_evaluators(db: Session, arena_challenge_id: uuid.UUID) -> List[Evaluator]:
    """The Arena Challenge's Arena Evaluators, by when they were added (then
    by username), each with their Votes there."""
    votes = (
        db.query(Battle.user_id, func.count(Battle.id).label("votes"))
        .filter(Battle.arena_challenge_id == arena_challenge_id, Battle.status == BattleStatus.VOTED)
        .group_by(Battle.user_id)
        .subquery()
    )
    rows = (
        db.query(ArenaChallengeEvaluator, User, func.coalesce(votes.c.votes, 0))
        .join(User, User.id == ArenaChallengeEvaluator.user_id)
        .outerjoin(votes, votes.c.user_id == ArenaChallengeEvaluator.user_id)
        .filter(ArenaChallengeEvaluator.arena_challenge_id == arena_challenge_id)
        .order_by(ArenaChallengeEvaluator.added_at, User.username)
        .all()
    )
    return [
        Evaluator(user=user, added_by=entry.added_by, added_at=entry.added_at, votes=count)
        for entry, user, count in rows
    ]


def add(
    db: Session, arena_challenge: ArenaChallenge, username_or_email: str, admin: User, now: datetime.datetime
) -> Evaluator:
    """Make the signed-up user with this username or email (case ignored) an
    Arena Evaluator of ``arena_challenge``.

    Args:
        db: The session; committed here. Nothing is stored on refusal.
        arena_challenge: The Arena Challenge, Live; its access may be either.
        username_or_email: How the admin names the user.
        admin: The admin adding them.
        now: When they were added, naive UTC.

    Returns:
        The new Arena Evaluator, with any Votes they cast there while it
        was ``open``.

    Raises:
        EvaluatorsOfClosedArenaChallenge, UserNotFound, AlreadyEvaluator.
    """
    try:
        _lock_live(db, arena_challenge)
        wanted = username_or_email.strip().lower()
        user = (
            db.query(User)
            .filter(or_(func.lower(User.username) == wanted, func.lower(User.email) == wanted))
            .first()
        )
        if user is None:
            raise UserNotFound()
        if _is_evaluator(db, arena_challenge.id, user.id):
            raise AlreadyEvaluator()
        db.add(
            ArenaChallengeEvaluator(
                arena_challenge_id=arena_challenge.id, user_id=user.id, added_by=admin.id, added_at=now
            )
        )
        db.commit()
    except IntegrityError as exc:
        # Two adds of the same user at once: the primary key refuses the second.
        db.rollback()
        raise AlreadyEvaluator() from exc
    except Exception:
        db.rollback()
        raise
    return next(e for e in list_evaluators(db, arena_challenge.id) if e.user.id == user.id)


def remove(db: Session, arena_challenge: ArenaChallenge, user_id: str) -> None:
    """Take a user off the Arena Challenge's Arena Evaluators: no new Battles
    there while its access is ``evaluators``. An Open Battle they already
    started can still be voted on, and their Votes and Ratings stay.

    Raises:
        EvaluatorsOfClosedArenaChallenge, NotAnEvaluator.
    """
    try:
        _lock_live(db, arena_challenge)
        entry = db.get(ArenaChallengeEvaluator, (arena_challenge.id, user_id))
        if entry is None:
            raise NotAnEvaluator()
        db.delete(entry)
        db.commit()
    except Exception:
        db.rollback()
        raise


def set_access(db: Session, arena_challenge: ArenaChallenge, access: ArenaChallengeAccess) -> ArenaChallenge:
    """Open the Arena Challenge to anyone signed in, or restrict it to its
    Arena Evaluators. The list of evaluators is kept either way.

    Raises:
        EvaluatorsOfClosedArenaChallenge.
    """
    try:
        _lock_live(db, arena_challenge)
        arena_challenge.access = access
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(arena_challenge)
    return arena_challenge


def _lock_live(db: Session, arena_challenge: ArenaChallenge) -> None:
    """Lock the Arena Challenge for the rest of the transaction, so a Close
    waits for this change, then refuse if it is Closed."""
    db.refresh(arena_challenge, with_for_update=True)
    if arena_challenge.status is ArenaChallengeStatus.CLOSED:
        raise EvaluatorsOfClosedArenaChallenge()
