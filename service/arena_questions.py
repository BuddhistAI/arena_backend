"""An Arena Challenge's Arena Questions: list (with how often each has been
battled), add and delete (see ``models.arena_question``).

Adding the first question turns the Arena Challenge into a preset-question
one: from then on its Battles are given a question by the server, and typed
input text is refused (``service.battles``).
"""

import datetime
import uuid
from typing import Dict, List, Optional, Sequence

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.arena_challenge import ArenaChallenge, ArenaChallengeStatus
from models.arena_question import ArenaQuestion
from models.battle import INPUT_TEXT_MAX_CHARACTERS, Battle, BattleStatus
from models.user import User

MAX_QUESTIONS_PER_ADD = 1000
"""The most questions one add may carry."""


class QuestionsOfClosedArenaChallenge(Exception):
    """The Arena Challenge is Closed, so its questions cannot change."""


class InvalidQuestions(Exception):
    """The questions to add are empty, too many, or one is too long; the
    message says which."""


class QuestionNotFound(Exception):
    """The Arena Challenge has no question with this id."""


class QuestionUsed(Exception):
    """A Battle was given this question, so deleting it would orphan its
    Vote."""


def done_by(db: Session, user: Optional[User]) -> Dict[uuid.UUID, int]:
    """For each Arena Challenge, how many of its questions ``user`` has
    finished: voted on or skipped at least once. A question finished twice
    counts once; an Open or Failed Battle does not count, nor one decided
    without them (``auto_result``). Empty for an anonymous visitor."""
    if user is None:
        return {}
    rows = (
        db.query(ArenaQuestion.arena_challenge_id, func.count(func.distinct(ArenaQuestion.id)))
        .join(Battle, Battle.question_id == ArenaQuestion.id)
        .filter(
            Battle.user_id == user.id,
            Battle.status.in_((BattleStatus.VOTED, BattleStatus.SKIPPED)),
            Battle.auto_result.is_(None),
        )
        .group_by(ArenaQuestion.arena_challenge_id)
        .all()
    )
    return dict(rows)


def add(
    db: Session,
    arena_challenge: ArenaChallenge,
    texts: Sequence[str],
    admin: User,
    now: datetime.datetime,
) -> List[ArenaQuestion]:
    """Append ``texts`` as new questions, numbered after the last one, in the
    order given. Each text is stored exactly as given, except that blank ones
    are refused.

    Args:
        db: The session; committed here. Nothing is stored on refusal.
        arena_challenge: The Arena Challenge to add them to.
        texts: The questions, 1 to ``MAX_QUESTIONS_PER_ADD`` of them.
        admin: The admin adding them.
        now: When they were added, naive UTC.

    Returns:
        The new questions, in order.

    Raises:
        QuestionsOfClosedArenaChallenge, InvalidQuestions.
    """
    try:
        # Locked, so two adds at once number their questions one after the
        # other, and a Close waits for this add.
        db.refresh(arena_challenge, with_for_update=True)
        if arena_challenge.status is ArenaChallengeStatus.CLOSED:
            raise QuestionsOfClosedArenaChallenge()
        _check_texts(texts)
        last = (
            db.query(func.max(ArenaQuestion.number))
            .filter(ArenaQuestion.arena_challenge_id == arena_challenge.id)
            .scalar()
        ) or 0
        questions = [
            ArenaQuestion(
                arena_challenge_id=arena_challenge.id,
                number=last + offset,
                text=text,
                added_by=admin.id,
                added_at=now,
            )
            for offset, text in enumerate(texts, start=1)
        ]
        db.add_all(questions)
        db.commit()
    except Exception:
        db.rollback()
        raise
    for question in questions:
        db.refresh(question)
    return questions


def _check_texts(texts: Sequence[str]) -> None:
    if not texts:
        raise InvalidQuestions("Add at least one question.")
    if len(texts) > MAX_QUESTIONS_PER_ADD:
        raise InvalidQuestions(f"Add at most {MAX_QUESTIONS_PER_ADD} questions at a time; got {len(texts)}.")
    for position, text in enumerate(texts, start=1):
        if not text.strip():
            raise InvalidQuestions(f"Question {position} is empty.")
        if len(text) > INPUT_TEXT_MAX_CHARACTERS:
            raise InvalidQuestions(
                f"Question {position} is {len(text)} characters long; a question takes at most "
                f"{INPUT_TEXT_MAX_CHARACTERS}."
            )


def delete(db: Session, arena_challenge: ArenaChallenge, question_id: uuid.UUID) -> None:
    """Delete a question no Battle has used. The other questions keep their
    numbers.

    Raises:
        QuestionsOfClosedArenaChallenge, QuestionNotFound, QuestionUsed.
    """
    try:
        db.refresh(arena_challenge, with_for_update=True)
        if arena_challenge.status is ArenaChallengeStatus.CLOSED:
            raise QuestionsOfClosedArenaChallenge()
        question = (
            db.query(ArenaQuestion)
            .filter(ArenaQuestion.id == question_id, ArenaQuestion.arena_challenge_id == arena_challenge.id)
            .with_for_update()
            .one_or_none()
        )
        if question is None:
            raise QuestionNotFound()
        if db.query(Battle.id).filter(Battle.question_id == question.id).first() is not None:
            raise QuestionUsed()
        db.delete(question)
        db.commit()
    except Exception:
        db.rollback()
        raise


