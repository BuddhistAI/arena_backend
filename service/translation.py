"""Translation for the Arena: the models are tested on Buddhist knowledge,
not on reading Tibetan, so a preset question is given to them in English and
their English answers are translated back for the evaluators.

- Questions: right after an admin uploads Arena Questions, each is translated
  into English (``translate_questions``, one call per question, several at
  once). The English version is stored on the question; admins can edit it,
  and "Translate missing" retries the ones that failed.
- Answers: once a Battle given an English question is ready, both outputs are
  translated back into the question's language by the same model with the
  same settings (``translate_outputs``), so any translation error falls on
  both sides alike.

The translation model is ``ARENA_TRANSLATION_MODEL`` (default
``DEFAULT_TRANSLATION_MODEL``), reached through the model gateway like any
Arena Model; it need not be in the Arena Model Pool.
"""

import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, Iterable, Optional

from sqlalchemy.orm import Session

from models.arena_question import ArenaQuestion
from models.battle import SIDES, Battle, Side
from ports.model_gateway import GenerationSettings, ModelGateway, ModelGatewayError

logger = logging.getLogger(__name__)

DEFAULT_TRANSLATION_MODEL = "google/gemini-4-carbon"
"""Used when ``ARENA_TRANSLATION_MODEL`` is not set."""

TRANSLATION_SETTINGS = GenerationSettings(
    temperature=0, max_tokens=16000, exclude_reasoning=True, reasoning_effort="low"
)
"""Tibetan takes many tokens, so far more room than a Battle's answers; the
model thinks little, so the room goes to the translation."""

PARALLEL_QUESTIONS = 8
"""How many questions are translated at once."""

ADMIN = "admin"
"""``translated_by`` once an admin edited the English version."""

ANSWER_IN_ENGLISH = (
    "Answer in English. Where it helps, you may give a Tibetan or Sanskrit term in brackets after "
    "its English rendering."
)
"""Added to the Arena Prompt of a Battle given an English question."""

QUESTION_PROMPT = (
    "You translate Buddhist study and exam questions from Tibetan into English. Translate the question "
    "faithfully and completely: keep its meaning, its scope, every part it asks for, and any text it "
    "quotes. Use standard English Buddhist terminology. Do not answer, explain or comment on the "
    "question. Reply with the English translation only."
)

ANSWER_PROMPT = (
    "You translate English answers about Buddhism into Tibetan, in Tibetan script. Translate the answer "
    "faithfully and completely: do not add, leave out, correct, shorten or improve anything, even where "
    "the answer is wrong. Keep its structure, lists, headings and quotations. Use standard Tibetan "
    "Buddhist terminology. Reply with the Tibetan translation only."
)


def translation_model() -> str:
    """The translation model's id (``ARENA_TRANSLATION_MODEL``); a FastAPI
    dependency, so tests can override it."""
    return os.getenv("ARENA_TRANSLATION_MODEL") or DEFAULT_TRANSLATION_MODEL


def translate(gateway: ModelGateway, model_id: str, prompt: str, text: str) -> str:
    """``text`` translated by ``model_id`` under ``prompt``.

    Raises:
        ModelGatewayError: The call failed, or the translation came back empty.
    """
    output = gateway.complete(model_id, system=prompt, user=text, settings=TRANSLATION_SETTINGS).output.strip()
    if not output:
        raise ModelGatewayError(f"{model_id} returned an empty translation")
    return output


def translate_questions(
    session_factory: Callable[[], Session],
    gateway: Optional[ModelGateway],
    model_id: str,
    question_ids: Iterable[uuid.UUID],
) -> None:
    """Translate each question into English and store it, or store why it
    failed. Several at once, each in its own session; a question someone
    translated or edited meanwhile is left alone. Never raises."""
    ids = list(question_ids)
    if not ids:
        return
    if gateway is None:
        _store_question_errors(session_factory, ids, "No inference provider is configured.")
        return
    with ThreadPoolExecutor(max_workers=PARALLEL_QUESTIONS, thread_name_prefix="QuestionTranslation") as pool:
        list(pool.map(lambda qid: _translate_question(session_factory, gateway, model_id, qid), ids))


def _translate_question(
    session_factory: Callable[[], Session], gateway: ModelGateway, model_id: str, question_id: uuid.UUID
) -> None:
    db = session_factory()
    try:
        question = db.get(ArenaQuestion, question_id)
        if question is None or question.text_en is not None:
            return
        text = question.text
        db.commit()  # not held open while the model translates
        try:
            english, error = translate(gateway, model_id, QUESTION_PROMPT, text), None
        except Exception as exc:  # noqa: BLE001  one question must not stop the others
            english, error = None, f"{model_id}: {exc}"
        question = db.get(ArenaQuestion, question_id, with_for_update=True)
        if question is not None and question.text_en is None:
            question.text_en = english
            question.translated_by = model_id if english is not None else None
            question.translation_error = error
        db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Translating Arena Question %s failed", question_id)
        db.rollback()
    finally:
        db.close()


def _store_question_errors(session_factory: Callable[[], Session], ids, error: str) -> None:
    db = session_factory()
    try:
        for question in db.query(ArenaQuestion).filter(ArenaQuestion.id.in_(ids), ArenaQuestion.text_en.is_(None)):
            question.translation_error = error
        db.commit()
    finally:
        db.close()


def translate_outputs(db: Session, gateway: ModelGateway, model_id: str, battle_id: uuid.UUID) -> None:
    """Translate a ready Battle's two outputs back into its source text's
    language, both at once, and store them; or store why it failed. Does
    nothing for a Battle whose models were given the input text as typed or
    uploaded. Never raises."""
    try:
        battle = db.get(Battle, battle_id)
        if battle is None or battle.source_text is None or battle.output_a is None or battle.output_b is None:
            return
        outputs: Dict[Side, str] = {side: getattr(battle, f"output_{side}") for side in SIDES}
        db.commit()
        with ThreadPoolExecutor(max_workers=len(SIDES), thread_name_prefix="AnswerTranslation") as pool:
            futures = {side: pool.submit(_translate_output, gateway, model_id, text) for side, text in outputs.items()}
            results = {side: future.result() for side, future in futures.items()}
        battle = db.get(Battle, battle_id, with_for_update=True)
        errors = [f"{side.upper()}: {error}" for side, (_, error) in results.items() if error]
        if errors:
            battle.output_translation_error = f"{model_id}: " + "; ".join(errors)
        else:
            for side, (translated, _) in results.items():
                setattr(battle, f"output_{side}_translated", translated)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Translating the outputs of Battle %s failed", battle_id)
        db.rollback()
        battle = db.get(Battle, battle_id)
        if battle is not None:
            battle.output_translation_error = f"Unexpected translation error: {exc}"
            db.commit()


def _translate_output(gateway: ModelGateway, model_id: str, text: str):
    # A completed empty answer remains empty in either language. Asking a
    # translator to fill it would add invented content and another charge.
    if not text.strip():
        return text, None
    try:
        return translate(gateway, model_id, ANSWER_PROMPT, text), None
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
