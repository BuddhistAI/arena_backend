"""Studio human voting challenges keep every question and answer in Tibetan and
in English.

When a question-answering challenge is published, or questions are added to
it, each question is translated into the other language: a Tibetan one into
English, an English one into Tibetan. The models are given the English version
and answer in English, and ``battle_worker`` translates their answers into
Tibetan (``service.translation``, as in the Arena's own challenges).

Where a challenge is metered (``service.funding``), translating questions is
paid from its budget like any other call, a batch at a time: the most a batch
can cost is reserved as a job in the predictions ledger, then replaced by
what it did cost.
"""

import logging
import uuid
from dataclasses import replace
from decimal import Decimal
from typing import Callable, List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy.orm import Session

from models.arena_question import ArenaQuestion
from models.funding import PredictionJob
from models.platform import Evaluation
from ports.clock import Clock
from ports.model_gateway import GenerationSettings, ModelGateway, ModelGatewayNotConfigured
from service import funding, studio_providers, translation

logger = logging.getLogger(__name__)

INTO = {"bo": "en", "en": "bo"}
"""The language a question in each input language is translated into."""

JOB_KIND = "question_translation"


def into(evaluation: Evaluation) -> Optional[translation.QuestionLanguage]:
    """The language this challenge's questions are translated into; None for
    one that is not translated: another task or method, or questions that are
    neither in Tibetan nor in English, or a test an AI judge grades too."""
    if evaluation.task != "question_answer" or "human" not in evaluation.methods:
        return None
    if evaluation.shared_answers:
        # People and the AI judge must read the same question and answers.
        return None
    return INTO.get(evaluation.input_language)


def begin(db: Session, evaluation: Evaluation, now) -> List[uuid.UUID]:
    """Mark the questions that are in one language only as being translated,
    for ``run`` to translate. Committed here.

    Returns:
        Their ids, by number; those already under way are left out.
    """
    if evaluation.arena_id is None or evaluation.status != "published" or into(evaluation) is None:
        return []
    questions = (
        db.query(ArenaQuestion)
        .filter(
            ArenaQuestion.arena_challenge_id == evaluation.arena_id,
            ArenaQuestion.text_en.is_(None),
            ArenaQuestion.text_bo.is_(None),
        )
        .order_by(ArenaQuestion.number)
        .with_for_update()
        .all()
    )
    started = [question for question in questions if not question.is_translating(now)]
    for question in started:
        question.translation_started_at, question.translation_error = now, None
    ids = [question.id for question in started]
    db.commit()
    return ids


def run(
    session_factory: Callable[[], Session],
    gateway_factory: Callable[[], ModelGateway],
    evaluation_id: uuid.UUID,
    question_ids: Sequence[uuid.UUID],
    clock: Clock,
) -> None:
    """Translate the questions ``begin`` marked, or store why not. Never
    raises."""
    size = translation.PARALLEL_QUESTIONS
    for start in range(0, len(question_ids), size):
        try:
            _run_batch(session_factory, gateway_factory, evaluation_id, question_ids[start:], size, clock)
        except (HTTPException, ModelGatewayNotConfigured) as exc:
            # No funding or no provider: the rest would fail the same way.
            reason = str(exc.detail) if isinstance(exc, HTTPException) else "No inference provider is configured."
            translation.store_question_errors(session_factory, question_ids[start:], reason)
            return
        except Exception:  # noqa: BLE001
            logger.exception("Translating the questions of evaluation %s failed", evaluation_id)
            translation.store_question_errors(
                session_factory, question_ids[start:], "The translation stopped unexpectedly. Try again."
            )
            return


def _run_batch(session_factory, gateway_factory, evaluation_id, remaining, size, clock) -> None:
    model_id = translation.translation_model()
    db = session_factory()
    try:
        evaluation = db.get(Evaluation, evaluation_id)
        language = into(evaluation)
        # Still under way, so a long upload is not taken for a lost one.
        db.query(ArenaQuestion).filter(
            ArenaQuestion.id.in_(remaining), ArenaQuestion.translation_started_at.isnot(None)
        ).update({ArenaQuestion.translation_started_at: clock()}, synchronize_session=False)
        ids = list(remaining[:size])
        texts = [text for (text,) in db.query(ArenaQuestion.text).filter(ArenaQuestion.id.in_(ids))]
        job = _reserve(db, evaluation, model_id, language, texts, clock())
        db.commit()
        if job is None:
            translation.translate_questions(
                session_factory, gateway_factory(), model_id, ids, into=language, settings_for=settings_for
            )
            return
        caps = {name: Decimal(value) for name, value in job.settings["price_caps"].items()}
        try:
            gateway = studio_providers.resolve(
                db, job.scope, job.version, job.created_by if job.source == "personal" else None
            )
        except Exception:
            _settle(db, job, Decimal(0), clock())  # nothing was sent
            raise
        db.commit()
        cost = translation.translate_questions(
            session_factory, gateway, model_id, ids, into=language,
            settings_for=lambda text: replace(settings_for(text), **caps),
        )
        _settle(db, job, cost, clock())
    finally:
        db.close()


def settings_for(text: str) -> GenerationSettings:
    """Room in proportion to the question, so that a short one does not
    reserve the budget of a long one."""
    return replace(translation.TRANSLATION_SETTINGS, max_tokens=min(16000, 2000 + 4 * len(text)))


def _reserve(db, evaluation, model_id, language, texts, now) -> Optional[PredictionJob]:
    """Reserve the most these questions can cost; None where the challenge
    is not metered.

    Raises:
        HTTPException: Its funding is missing, or does not cover them.
    """
    caps = funding.translation_caps(db, evaluation, model_id)
    if caps is None:
        return None
    prompt = translation.QUESTION_PROMPTS[language]
    maximum = sum(
        (len(prompt.encode()) + len(text.encode()) + 1024) * caps["max_prompt_price"]
        + settings_for(text).max_tokens * caps["max_completion_price"]
        for text in texts
    )
    job = PredictionJob(
        id=uuid.uuid4(), evaluation_id=evaluation.id, created_by=evaluation.owner_id, created_at=now, updated=now,
        settings=dict(kind=JOB_KIND, name="Question translation", model_id=model_id, package_hash=None,
                      price_caps={name: str(value) for name, value in caps.items()}),
        state="running", budget_usd=maximum, amount=maximum,
    )
    funding.reserve_run(db, job, evaluation, prediction=True)
    return job


def _settle(db, job, cost: Optional[Decimal], now) -> None:
    db.refresh(job, with_for_update=True)
    if job.state == "running":
        job.updated = now
        if cost is None:
            # Held at the reservation until staff confirm the bill.
            job.state = "uncertain"
        else:
            job.state, job.spent, job.amount = "completed", cost, cost
    db.commit()
