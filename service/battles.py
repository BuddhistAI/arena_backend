"""Battles of the Zero-shot Arena: start and read (see GLOSSARY.md, RFC 4).

Starting a Battle validates (Arena Challenge, input text, pool), then
reserves in one transaction that locks the user's row, draws two different
Arena Models at random from the Arena Challenge's Arena Model Pool and stores
the Battle ``generating``. The
Battle generation worker (``battle_worker.py``) does the rest.

Other Battle operations live next to these: the Open Battle check (one per
user) and the Daily Battle Limit run inside ``_reserve``; the quota, Vote and
the admin list get their own functions.
"""

import datetime
import random
import uuid
from dataclasses import dataclass
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.battle import (
    INPUT_TEXT_MAX_CHARACTERS,
    OPEN_BATTLE_PER_USER_INDEX,
    OPEN_BATTLE_STATUSES,
    Battle,
    BattleStatus,
    VoteResult,
)
from models.user import ADMIN_ROLE, User
from models.arena_challenge import ArenaChallenge, ArenaChallengeStatus, ArenaChallengeType
from service import arena_evaluators, arena_model_pool, rating
from service.arena_challenges import ArenaChallengeNotFound


class ArenaChallengeClosed(Exception):
    """The Arena Challenge is Closed and accepts no new Battles."""


class InvalidInputText(Exception):
    """The input text is empty or too long; the message says which."""


class NotAnArenaEvaluator(Exception):
    """The Arena Challenge's access is ``evaluators`` and the user is neither
    one of its Arena Evaluators nor an admin."""


class NotEnoughArenaModels(Exception):
    """The Arena Challenge's Arena Model Pool has fewer than two Arena Models,
    so no Battle can be drawn."""


class OpenBattleExists(Exception):
    """The user has an Open Battle and must vote on it before starting another."""

    def __init__(self, battle_id: uuid.UUID):
        super().__init__(f"Open Battle {battle_id}")
        self.battle_id = battle_id


class DailyBattleLimitReached(Exception):
    """The user has started ``limit`` Battles today (Failed Battles aside)."""

    def __init__(self, limit: int, used: int, resets_at: datetime.datetime):
        super().__init__(f"{used} of {limit} Battles used; resets at {resets_at}")
        self.limit = limit
        self.used = used
        self.resets_at = resets_at


def start(
    db: Session,
    user: User,
    arena_challenge_id: uuid.UUID,
    input_text: str,
    now: datetime.datetime,
    daily_battle_limit: int,
) -> Battle:
    """Store a new Battle, ``generating``, for the worker to generate.

    Args:
        db: The session; committed here. Nothing is stored on refusal.
        user: The signed-in user starting it.
        arena_challenge_id: The Live Arena Challenge to battle in.
        input_text: The text to translate, or the question to answer, kept
            exactly as given.
        now: The start time, naive UTC; the Battle counts on its UTC day.
        daily_battle_limit: Battles a non-admin may start per UTC day.

    Returns:
        The stored Battle, with Model A and Model B drawn.

    Raises:
        ArenaChallengeNotFound, ArenaChallengeClosed, NotAnArenaEvaluator,
        InvalidInputText, NotEnoughArenaModels, OpenBattleExists,
        DailyBattleLimitReached.
    """
    try:
        arena_challenge = _live_arena_challenge(db, arena_challenge_id)
        _check_may_battle(db, arena_challenge, user)
        _check_input_text(input_text, arena_challenge.type)
        # Drawn uniformly: ``random.sample`` picks two different ones in
        # random order, so A and B are assigned at random too.
        pool = arena_model_pool.pool_model_ids(db, arena_challenge.id)
        if len(pool) < 2:
            raise NotEnoughArenaModels()
        _reserve(db, user, now, daily_battle_limit)
        model_a, model_b = random.sample(pool, 2)
        battle = Battle(
            arena_challenge_id=arena_challenge.id,
            user_id=user.id,
            input_text=input_text,
            model_a=model_a,
            model_b=model_b,
            status=BattleStatus.GENERATING,
            created_at=now,
        )
        db.add(battle)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _raise_if_open_battle_exists(db, user, exc)
        raise
    except Exception:
        db.rollback()
        raise
    db.refresh(battle)
    return battle


def _raise_if_open_battle_exists(db: Session, user: User, exc: IntegrityError) -> None:
    """The database's one-Open-Battle index refused the insert, which the
    check in ``_reserve`` should have prevented: refuse with the same error."""
    if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != OPEN_BATTLE_PER_USER_INDEX:
        return
    open_battle = open_battle_of(db, user)
    if open_battle is not None:
        raise OpenBattleExists(open_battle.id) from exc


def check_start(db: Session, user: User, arena_challenge_id: uuid.UUID, input_text: str) -> None:
    """The refusals of ``start`` that come before the model gateway is
    needed, checked without locks and without storing anything, so that a
    caller can answer them before refusing for a missing inference provider
    key.
    ``start`` checks again under lock.

    Raises:
        ArenaChallengeNotFound, ArenaChallengeClosed, NotAnArenaEvaluator,
        InvalidInputText.
    """
    try:
        arena_challenge = _check_live(db.get(ArenaChallenge, arena_challenge_id))
        _check_may_battle(db, arena_challenge, user)
        _check_input_text(input_text, arena_challenge.type)
    finally:
        db.rollback()  # ``start`` must read the Arena Challenge afresh, under lock


def _check_may_battle(db: Session, arena_challenge: ArenaChallenge, user: User) -> None:
    """Only its Arena Evaluators and admins may battle in an Arena Challenge
    whose access is ``evaluators``."""
    if not arena_evaluators.may_battle(db, arena_challenge, user):
        raise NotAnArenaEvaluator()


def _live_arena_challenge(db: Session, arena_challenge_id: uuid.UUID) -> ArenaChallenge:
    # Shared lock: a Close waits for this start to finish, and vice versa, so
    # no Battle starts in an Arena Challenge Closed a moment before.
    arena_challenge = (
        db.query(ArenaChallenge)
        .filter(ArenaChallenge.id == arena_challenge_id)
        .with_for_update(read=True)
        .one_or_none()
    )
    return _check_live(arena_challenge)


def _check_live(arena_challenge: Optional[ArenaChallenge]) -> ArenaChallenge:
    if arena_challenge is None:
        raise ArenaChallengeNotFound()
    if arena_challenge.status is ArenaChallengeStatus.CLOSED:
        raise ArenaChallengeClosed()
    return arena_challenge


EMPTY_INPUT_TEXT = {
    ArenaChallengeType.TRANSLATION: "Enter a text to translate.",
    ArenaChallengeType.QUESTION_ANSWER: "Enter a question.",
}
"""The refusal of an empty input text, by the Arena Challenge's type."""


def _check_input_text(input_text: str, arena_challenge_type: ArenaChallengeType) -> None:
    if not input_text.strip():
        raise InvalidInputText(EMPTY_INPUT_TEXT[arena_challenge_type])
    if len(input_text) > INPUT_TEXT_MAX_CHARACTERS:
        raise InvalidInputText(
            f"The text is {len(input_text)} characters long; a Battle takes at most "
            f"{INPUT_TEXT_MAX_CHARACTERS}."
        )


def _reserve(db: Session, user: User, now: datetime.datetime, daily_battle_limit: int) -> None:
    """Lock the user's row for the rest of the transaction, so two starts at
    once by the same user are checked one after the other, then refuse the
    start if the user may not have another Battle yet: an Open Battle first
    (409), then the Daily Battle Limit (429)."""
    db.query(User).filter(User.id == user.id).with_for_update().one()
    open_battle = open_battle_of(db, user)
    if open_battle is not None:
        raise OpenBattleExists(open_battle.id)
    today = quota(db, user, now, daily_battle_limit)
    if not today.exempt and today.remaining == 0:
        raise DailyBattleLimitReached(today.limit, today.used, today.resets_at)


@dataclass(frozen=True)
class BattleQuota:
    """A user's Daily Battle Limit on one UTC day. ``exempt`` users (admins)
    are never refused; their ``used`` is counted all the same."""

    limit: int
    used: int
    remaining: int
    resets_at: datetime.datetime
    exempt: bool


def quota(db: Session, user: User, now: datetime.datetime, daily_battle_limit: int) -> BattleQuota:
    """How many Battles ``user`` has started on ``now``'s UTC day, Failed
    Battles aside, and when the count resets (the next 00:00 UTC). A Battle
    counts on the day it was started, whenever it is voted on."""
    day_start = datetime.datetime.combine(now.date(), datetime.time())
    resets_at = day_start + datetime.timedelta(days=1)
    used = (
        db.query(func.count(Battle.id))
        .filter(
            Battle.user_id == user.id,
            Battle.created_at >= day_start,
            Battle.created_at < resets_at,
            Battle.status != BattleStatus.FAILED,
        )
        .scalar()
    )
    return BattleQuota(
        limit=daily_battle_limit,
        used=used,
        remaining=max(daily_battle_limit - used, 0),
        resets_at=resets_at,
        exempt=user.role == ADMIN_ROLE,
    )


def open_battle_of(db: Session, user: User) -> Optional[Battle]:
    """The user's Open Battle (generating or ready), or None. There is at
    most one: ``start`` refuses a second, and the database enforces it."""
    return (
        db.query(Battle)
        .filter(Battle.user_id == user.id, Battle.status.in_(OPEN_BATTLE_STATUSES))
        .one_or_none()
    )


class NotTheStarter(Exception):
    """Only the user who started a Battle may vote on it."""


class NotReadyToVote(Exception):
    """The Battle is not ``ready``: still generating, failed, or already voted."""


def vote(db: Session, user: User, battle_id: uuid.UUID, result: VoteResult, now: datetime.datetime) -> Battle:
    """Record ``user``'s Vote on their ready Battle, set it ``voted`` and, in
    the same transaction, move both Arena Models' Ratings (``service.rating``).

    Args:
        db: The session; committed here. Nothing changes on refusal.
        user: The voter; must be the Battle's starter.
        battle_id: The Battle voted on (it must exist).
        result: What the user voted.
        now: The vote time, naive UTC.

    Returns:
        The voted Battle.

    Raises:
        NotTheStarter, NotReadyToVote.
    """
    try:
        # Locked, so two Votes at once on the same Battle are taken one
        # after the other and the second finds it voted.
        battle = db.query(Battle).filter(Battle.id == battle_id).with_for_update().one()
        if battle.user_id != user.id:
            raise NotTheStarter()
        if battle.status is not BattleStatus.READY:
            raise NotReadyToVote()
        battle.status = BattleStatus.VOTED
        battle.result = result
        battle.voted_at = now
        rating.apply_vote(db, battle, now)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(battle)
    return battle


def list_for_arena_challenge(db: Session, arena_challenge_id: uuid.UUID) -> List[Battle]:
    """Every Battle of the Arena Challenge, by any user and in any status,
    newest first. Admin oversight only: Battles are otherwise private to
    their starter.

    Raises:
        ArenaChallengeNotFound.
    """
    if db.get(ArenaChallenge, arena_challenge_id) is None:
        raise ArenaChallengeNotFound()
    return (
        db.query(Battle)
        .filter(Battle.arena_challenge_id == arena_challenge_id)
        .order_by(Battle.created_at.desc(), Battle.id)
        .all()
    )


def get(db: Session, battle_id: uuid.UUID) -> Optional[Battle]:
    """The Battle with this id, or None."""
    return db.get(Battle, battle_id)


def can_read(battle: Battle, viewer: User) -> bool:
    """Only the Battle's starter and admins may read a Battle."""
    return viewer.role == ADMIN_ROLE or battle.user_id == viewer.id
