"""Battles of the Zero-shot Arena: start and read (see GLOSSARY.md, RFC 4).

Starting a Battle validates (Arena Challenge, input text, pool), then
reserves in one transaction that locks the user's row, draws two different
Arena Models from the Arena Challenge's Arena Model Pool and stores the
Battle ``generating``. The Battle generation worker (``battle_worker.py``)
does the rest.

Where users type the input text, the two Arena Models are drawn at random.
In an Arena Challenge with Arena Questions the user types nothing: the
server gives the Battle the question this user has been given least (then
the one battled least overall), and the pair of Arena Models that has met
least (then least on that question), so questions and pairs are covered
evenly. Ties are broken at random.

Other Battle operations live next to these: the Open Battle check (one per
user) and the Daily Battle Limit run inside ``_reserve``; the quota, Vote and
the admin list get their own functions.
"""

import datetime
import itertools
import random
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from sqlalchemy import and_, func, or_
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
from models.arena_question import ArenaQuestion
from service import arena_evaluators, arena_model_pool, rating
from service.arena_challenges import ArenaChallengeNotFound


class ArenaChallengeClosed(Exception):
    """The Arena Challenge is Closed and accepts no new Battles."""


class InvalidInputText(Exception):
    """The input text is missing, empty or too long, or was given where the
    Arena Challenge has Arena Questions; the message says which."""


class NotAnArenaEvaluator(Exception):
    """The Arena Challenge's access is ``evaluators`` and the user is neither
    one of its Arena Evaluators nor an admin."""


class NotEnoughArenaModels(Exception):
    """The Arena Challenge's Arena Model Pool has fewer than two Arena Models,
    so no Battle can be drawn."""


class QuestionsBeingTranslated(Exception):
    """The Arena Challenge's first questions are still being translated, so
    none can be given in both languages yet."""


class AnswersNotReady(Exception):
    """People grade the answers of the AI judge's run here, and those are not
    all saved yet."""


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
    input_text: Optional[str],
    now: datetime.datetime,
    daily_battle_limit: int,
) -> Battle:
    """Store a new Battle, ``generating``, for the worker to generate.

    Args:
        db: The session; committed here. Nothing is stored on refusal.
        user: The signed-in user starting it.
        arena_challenge_id: The Live Arena Challenge to battle in.
        input_text: The text to translate, or the question to answer, kept
            exactly as given; None in an Arena Challenge with Arena
            Questions, where the server picks the question.
        now: The start time, naive UTC; the Battle counts on its UTC day.
        daily_battle_limit: Battles a non-admin may start per UTC day.

    Returns:
        The stored Battle, with Model A and Model B drawn.

    Raises:
        ArenaChallengeNotFound, ArenaChallengeClosed, NotAnArenaEvaluator,
        InvalidInputText, NotEnoughArenaModels, OpenBattleExists,
        DailyBattleLimitReached, QuestionsBeingTranslated, AnswersNotReady.
    """
    try:
        arena_challenge = _live_arena_challenge(db, arena_challenge_id)
        _check_may_battle(db, arena_challenge, user)
        preset = _has_questions(db, arena_challenge.id)
        _check_input(input_text, arena_challenge.type, preset)
        pool = arena_model_pool.pool_model_ids(db, arena_challenge.id)
        if len(pool) < 2:
            raise NotEnoughArenaModels()
        # Serialize funded admissions before locking either participant or
        # creator. A creator may be voting at the same time as another user.
        from models.funding import Policy
        from service.platform_access import for_arena
        evaluation = for_arena(db, arena_challenge.id)
        if evaluation:
            db.get(Policy, 1, with_for_update=True)
        saved = _saved_answers(db, evaluation) if evaluation and evaluation.shared_answers else None
        _reserve(db, user, now, daily_battle_limit)
        question = None
        source_text = None
        if preset:
            question = _next_question(db, user, arena_challenge.id, now, only=None if saved is None else saved.keys())
            if saved is not None:
                pool = [model for model in pool if model in saved[question.id]]
            # The models are given the English version where the question is
            # in both languages, and answer in English; the evaluators see
            # both versions.
            input_text, source_text = question.for_models
            model_a, model_b = _least_met_pair(db, arena_challenge.id, pool, question.id)
        else:
            # Drawn uniformly: ``random.sample`` picks two different ones in
            # random order, so A and B are assigned at random too.
            model_a, model_b = random.sample(pool, 2)
        from service.configurations import snapshot
        settings, execution = snapshot(db, arena_challenge.id, {"a": model_a, "b": model_b})
        # Both sides search the web, or neither, as the starter chose in Settings.
        settings = {side: {**side_settings, "web_search": bool(user.web_search)}
                    for side, side_settings in settings.items()}
        battle = Battle(
            arena_challenge_id=arena_challenge.id,
            user_id=user.id,
            question_id=question.id if question is not None else None,
            input_text=input_text,
            source_text=source_text,
            model_a=model_a,
            model_b=model_b,
            generation_settings=settings, execution=execution,
            status=BattleStatus.GENERATING,
            created_at=now,
        )
        db.add(battle)
        if saved is not None:
            # The answers exist already: no model call, no worker, no charge.
            battle.output_a, battle.output_b = saved[question.id][model_a], saved[question.id][model_b]
            battle.status = BattleStatus.READY
        else:
            db.flush()
            from service.funding import reserve
            reserve(db, battle, arena_challenge)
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


def _saved_answers(db: Session, evaluation) -> dict:
    """The answers that people and the AI judge both grade:
    {question id: {model id: answer}}. An empty answer is left out, and so is
    a question with fewer than two answers: there is nothing to compare."""
    from models.platform import AiAnswer, AiRun

    run = db.get(AiRun, evaluation.shared_run_id) if evaluation.shared_run_id else None
    if run is None:
        raise AnswersNotReady()
    texts = {str(case["id"]): case["input"] for case in run.inputs}
    questions = {
        text: question_id
        for question_id, text in db.query(ArenaQuestion.id, ArenaQuestion.text).filter(
            ArenaQuestion.arena_challenge_id == evaluation.arena_id
        )
    }
    answers: dict = {}
    for input_id, model_id, output in db.query(AiAnswer.input_id, AiAnswer.model_id, AiAnswer.output).filter(
        AiAnswer.run_id == run.id
    ):
        question_id = questions.get(texts.get(input_id))
        if question_id is not None and output.strip():
            answers.setdefault(question_id, {})[model_id] = output
    answers = {question_id: by_model for question_id, by_model in answers.items() if len(by_model) >= 2}
    if not answers:
        raise NotEnoughArenaModels()
    return answers


def _raise_if_open_battle_exists(db: Session, user: User, exc: IntegrityError) -> None:
    """The database's one-Open-Battle index refused the insert, which the
    check in ``_reserve`` should have prevented: refuse with the same error."""
    if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != OPEN_BATTLE_PER_USER_INDEX:
        return
    open_battle = open_battle_of(db, user)
    if open_battle is not None:
        raise OpenBattleExists(open_battle.id) from exc


def check_start(db: Session, user: User, arena_challenge_id: uuid.UUID, input_text: Optional[str]) -> None:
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
        _check_input(input_text, arena_challenge.type, _has_questions(db, arena_challenge.id))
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


PRESET_QUESTIONS = "This Arena Challenge gives its own questions; start a Battle without input text."
"""The refusal of typed input text in an Arena Challenge with Arena Questions."""


def _has_questions(db: Session, arena_challenge_id: uuid.UUID) -> bool:
    return (
        db.query(ArenaQuestion.id).filter(ArenaQuestion.arena_challenge_id == arena_challenge_id).first()
        is not None
    )


def _check_input(input_text: Optional[str], arena_challenge_type: ArenaChallengeType, preset: bool) -> None:
    """Typed input text where users type it; none where the server gives
    the question."""
    if preset:
        if input_text is not None:
            raise InvalidInputText(PRESET_QUESTIONS)
        return
    if input_text is None or not input_text.strip():
        raise InvalidInputText(EMPTY_INPUT_TEXT[arena_challenge_type])
    if len(input_text) > INPUT_TEXT_MAX_CHARACTERS:
        raise InvalidInputText(
            f"The text is {len(input_text)} characters long; a Battle takes at most "
            f"{INPUT_TEXT_MAX_CHARACTERS}."
        )


def _next_question(
    db: Session, user: User, arena_challenge_id: uuid.UUID, now: datetime.datetime, only=None
) -> ArenaQuestion:
    """The question to give ``user``'s next Battle: the one given to this user
    least, then the one battled least by anyone, Failed Battles aside; ties
    at random. A Battle decided without this user (``auto_result``) does not
    count as given to them: they get that question again, with another pair. Once any question is in both languages, only those that are
    are given, so every Battle tests the models in English. Locked for share, so it cannot be deleted before the Battle
    that uses it is stored. ``only``: the ids that may be given; None for all."""
    counted = and_(Battle.question_id == ArenaQuestion.id, Battle.status != BattleStatus.FAILED)
    rows = (
        db.query(
            ArenaQuestion.id,
            func.count(Battle.id).filter(Battle.user_id == user.id, Battle.auto_result.is_(None)),
            func.count(Battle.id),
            or_(ArenaQuestion.text_en.isnot(None), ArenaQuestion.text_bo.isnot(None)),
        )
        .outerjoin(Battle, counted)
        .filter(ArenaQuestion.arena_challenge_id == arena_challenge_id)
        .group_by(ArenaQuestion.id)
        .all()
    )
    if only is not None:
        rows = [row for row in rows if row[0] in only]
    translated = [(qid, by_user, overall) for qid, by_user, overall, both in rows if both]
    if not translated and any(
        question.is_translating(now)
        for question in db.query(ArenaQuestion).filter(
            ArenaQuestion.arena_challenge_id == arena_challenge_id, ArenaQuestion.translation_started_at.isnot(None)
        )
    ):
        raise QuestionsBeingTranslated()
    rows = translated or [(qid, by_user, overall) for qid, by_user, overall, _ in rows]
    fewest = min((by_user, overall) for _, by_user, overall in rows)
    question_id = random.choice([qid for qid, by_user, overall in rows if (by_user, overall) == fewest])
    return db.query(ArenaQuestion).filter(ArenaQuestion.id == question_id).with_for_update(read=True).one()


def _least_met_pair(
    db: Session, arena_challenge_id: uuid.UUID, pool: Sequence[str], question_id: uuid.UUID
) -> Tuple[str, str]:
    """Model A and Model B for a Battle on ``question_id``: of all pairs in
    ``pool``, the one that has met least in this Arena Challenge, then least
    on this question, Failed Battles aside; ties at random, and A and B in
    random order."""
    rows = (
        db.query(
            Battle.model_a,
            Battle.model_b,
            func.count(Battle.id),
            func.count(Battle.id).filter(Battle.question_id == question_id),
        )
        .filter(Battle.arena_challenge_id == arena_challenge_id, Battle.status != BattleStatus.FAILED)
        .group_by(Battle.model_a, Battle.model_b)
        .all()
    )
    met: Counter = Counter()
    met_on_question: Counter = Counter()
    for model_a, model_b, overall, on_question in rows:
        pair = frozenset((model_a, model_b))
        met[pair] += overall
        met_on_question[pair] += on_question
    pairs = [frozenset(pair) for pair in itertools.combinations(sorted(set(pool)), 2)]
    fewest = min((met[pair], met_on_question[pair]) for pair in pairs)
    chosen = random.choice([pair for pair in pairs if (met[pair], met_on_question[pair]) == fewest])
    model_a, model_b = random.sample(sorted(chosen), 2)
    return model_a, model_b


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
    Battles and those decided without them (``auto_result``) aside, and when
    the count resets (the next 00:00 UTC). A Battle counts on the day it was
    started, whenever it is voted on."""
    day_start = datetime.datetime.combine(now.date(), datetime.time())
    resets_at = day_start + datetime.timedelta(days=1)
    used = (
        db.query(func.count(Battle.id))
        .filter(
            Battle.user_id == user.id,
            Battle.created_at >= day_start,
            Battle.created_at < resets_at,
            Battle.status != BattleStatus.FAILED,
            Battle.auto_result.is_(None),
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


def vote(
    db: Session,
    user: User,
    battle_id: uuid.UUID,
    result: VoteResult,
    now: datetime.datetime,
    note: Optional[str] = None,
) -> Battle:
    """Record ``user``'s Vote on their ready Battle, set it ``voted`` and, in
    the same transaction, move both Arena Models' Ratings (``service.rating``).

    Args:
        db: The session; committed here. Nothing changes on refusal.
        user: The voter; must be the Battle's starter.
        battle_id: The Battle voted on (it must exist).
        result: What the user voted.
        now: The vote time, naive UTC.
        note: The user's note on the outputs, stored with the Vote; None
            for none.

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
        from service import platform_access
        evaluation = platform_access.for_arena(db, battle.arena_challenge_id)
        if evaluation is not None and (
            "human" not in evaluation.methods or not platform_access.participates(db, evaluation, user)
        ):
            # Public rankings never grant voting rights. Recheck assignments
            # when recording a vote, including after a reviewer is removed.
            raise NotAnArenaEvaluator()
        battle.status = BattleStatus.VOTED
        battle.result = result
        battle.voted_at = now
        battle.note = note
        rating.apply_vote(db, battle, now)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(battle)
    return battle


class NotOpen(Exception):
    """The Battle is not Open (generating or ready): already voted, skipped
    or failed."""


def skip(db: Session, user: User, battle_id: uuid.UUID, note: Optional[str] = None) -> Battle:
    """Move on from ``user``'s Open Battle without voting: it becomes
    ``skipped``, no Rating moves, and the user may start their next Battle.
    The worker leaves a skipped Battle alone if it was still generating. In
    an Arena Challenge with Arena Questions, a skipped question counts as
    given to the user, so their next Battle gets another one first.

    Raises:
        NotTheStarter, NotOpen.
    """
    try:
        battle = db.query(Battle).filter(Battle.id == battle_id).with_for_update().one()
        if battle.user_id != user.id:
            raise NotTheStarter()
        if battle.status not in OPEN_BATTLE_STATUSES:
            raise NotOpen()
        battle.status = BattleStatus.SKIPPED
        battle.note = note
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(battle)
    return battle


def get(db: Session, battle_id: uuid.UUID) -> Optional[Battle]:
    """The Battle with this id, or None."""
    return db.get(Battle, battle_id)


def can_read(battle: Battle, viewer: User) -> bool:
    """Only the Battle's starter and admins may read a Battle."""
    return viewer.role == ADMIN_ROLE or battle.user_id == viewer.id
