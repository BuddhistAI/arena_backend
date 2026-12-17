"""An Arena Challenge's Arena Questions: list (with how often each has been
battled), add and delete (see ``models.arena_question``).

Adding the first question turns the Arena Challenge into a preset-question
one: from then on its Battles are given a question by the server, and typed
input text is refused (``service.battles``).
"""

import datetime
import uuid
from dataclasses import dataclass
from typing import List, Sequence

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


@dataclass(frozen=True)
class QuestionProgress:
    """One Arena Question and how far its battling has got."""

    question: ArenaQuestion
    battles: int
    """Battles given it, Failed Battles aside."""
    votes: int
    """Of those, the ones voted on."""


def list_with_progress(db: Session, arena_challenge_id: uuid.UUID) -> List[QuestionProgress]:
    """The Arena Challenge's questions by number, each with its Battle and
    Vote counts."""
    battles = func.count(Battle.id).filter(Battle.status != BattleStatus.FAILED)
    votes = func.count(Battle.id).filter(Battle.status == BattleStatus.VOTED)
    rows = (
        db.query(ArenaQuestion, battles, votes)
        .outerjoin(Battle, Battle.question_id == ArenaQuestion.id)
        .filter(ArenaQuestion.arena_challenge_id == arena_challenge_id)
        .group_by(ArenaQuestion.id)
        .order_by(ArenaQuestion.number)
        .all()
    )
    return [QuestionProgress(question=q, battles=b, votes=v) for q, b, v in rows]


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


def untranslated_ids(db: Session, arena_challenge_id: uuid.UUID) -> List[uuid.UUID]:
    """The Arena Challenge's questions in one language only so far, by number."""
    return [
        qid
        for (qid,) in db.query(ArenaQuestion.id)
        .filter(
            ArenaQuestion.arena_challenge_id == arena_challenge_id,
            ArenaQuestion.text_en.is_(None),
            ArenaQuestion.text_bo.is_(None),
        )
        .order_by(ArenaQuestion.number)
    ]


def clear_translation_errors(db: Session, question_ids: Sequence[uuid.UUID]) -> None:
    """Forget the last failure of these questions, as their translation is
    about to be tried again."""
    if question_ids:
        db.query(ArenaQuestion).filter(ArenaQuestion.id.in_(question_ids)).update(
            {ArenaQuestion.translation_error: None}, synchronize_session=False
        )
        db.commit()


def set_english(db: Session, arena_challenge: ArenaChallenge, question_id: uuid.UUID, text_en: str) -> ArenaQuestion:
    """An admin's English version of a question; Battles started from now on
    give it to the models. Battles already started keep what they were given.

    Raises:
        QuestionsOfClosedArenaChallenge, QuestionNotFound, InvalidQuestions.
    """
    from service.translation import ADMIN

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
        if not text_en.strip():
            raise InvalidQuestions("The English version is empty.")
        if len(text_en) > INPUT_TEXT_MAX_CHARACTERS:
            raise InvalidQuestions(
                f"The English version is {len(text_en)} characters long; a question takes at most "
                f"{INPUT_TEXT_MAX_CHARACTERS}."
            )
        question.text_en = text_en.strip()
        question.translated_by = ADMIN
        question.translation_error = None
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(question)
    return question
