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

Studio challenges use the same two steps, for questions uploaded in Tibetan or
in English (``service.studio_translation``).

The translation model is ``ARENA_TRANSLATION_MODEL`` (default
``DEFAULT_TRANSLATION_MODEL``), reached through the model gateway like any
Arena Model; it need not be in the Arena Model Pool.
"""

import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Callable, Dict, Iterable, Literal, Mapping, Optional

from sqlalchemy.orm import Session

from models.arena_question import ArenaQuestion
from models.battle import SIDES, Battle, Side
from ports.model_gateway import GenerationSettings, ModelGateway, ModelGatewayNoVisibleAnswer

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

QUESTION_INTO_TIBETAN_PROMPT = (
    "You translate Buddhist study and exam questions from English into Tibetan, in Tibetan script. Translate "
    "the question faithfully and completely: keep its meaning, its scope, every part it asks for, and any text "
    "it quotes. Use standard Tibetan Buddhist terminology. Do not answer, explain or comment on the question. "
    "Reply with the Tibetan translation only."
)

QuestionLanguage = Literal["en", "bo"]
"""The language a question is translated into; it names the column too."""
QUESTION_PROMPTS: Dict[QuestionLanguage, str] = {"en": QUESTION_PROMPT, "bo": QUESTION_INTO_TIBETAN_PROMPT}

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


@dataclass(frozen=True)
class Translated:
    """What one translation call came back with."""

    text: Optional[str] = None
    error: Optional[str] = None
    cost_usd: Optional[Decimal] = None
    """What the call cost; None where the provider did not confirm it."""


def translate(
    gateway: ModelGateway, model_id: str, prompt: str, text: str, settings: GenerationSettings = TRANSLATION_SETTINGS
) -> Translated:
    """``text`` translated by ``model_id`` under ``prompt``. Never raises."""
    try:
        completion = gateway.complete(model_id, system=prompt, user=text, settings=settings)
    except ModelGatewayNoVisibleAnswer as exc:
        return Translated(error=str(exc), cost_usd=exc.completion.usage.cost_usd)
    except Exception as exc:  # noqa: BLE001  one text must not stop the others
        return Translated(error=str(exc))
    output = completion.output.strip()
    if not output:
        return Translated(error=f"{model_id} returned an empty translation", cost_usd=completion.usage.cost_usd)
    return Translated(text=output, cost_usd=completion.usage.cost_usd)


def total_cost(costs: Iterable[Optional[Decimal]]) -> Optional[Decimal]:
    """The sum of ``costs``, or None if any of them is not known."""
    costs = list(costs)
    return None if None in costs else sum(costs, Decimal(0))


def translate_questions(
    session_factory: Callable[[], Session],
    gateway: Optional[ModelGateway],
    model_id: str,
    question_ids: Iterable[uuid.UUID],
    *,
    into: QuestionLanguage = "en",
    settings_for: Callable[[str], GenerationSettings] = lambda text: TRANSLATION_SETTINGS,
) -> Optional[Decimal]:
    """Translate each question into English (or Tibetan) and store it, or
    store why it failed. Several at once, each in its own session; a question
    someone translated or edited meanwhile is left alone. Never raises.

    Returns:
        What the calls cost, or None where a provider did not confirm it.
    """
    ids = list(question_ids)
    if not ids:
        return Decimal(0)
    if gateway is None:
        store_question_errors(session_factory, ids, "No inference provider is configured.")
        return Decimal(0)
    with ThreadPoolExecutor(max_workers=PARALLEL_QUESTIONS, thread_name_prefix="QuestionTranslation") as pool:
        costs = pool.map(
            lambda qid: _translate_question(session_factory, gateway, model_id, qid, into, settings_for), ids
        )
        return total_cost(costs)


def _translate_question(
    session_factory: Callable[[], Session],
    gateway: ModelGateway,
    model_id: str,
    question_id: uuid.UUID,
    into: QuestionLanguage,
    settings_for: Callable[[str], GenerationSettings],
) -> Optional[Decimal]:
    db = session_factory()
    cost: Optional[Decimal] = Decimal(0)
    try:
        question = db.get(ArenaQuestion, question_id)
        if question is None or question.is_translated:
            return cost
        text = question.text
        db.commit()  # not held open while the model translates
        result = translate(gateway, model_id, QUESTION_PROMPTS[into], text, settings_for(text))
        cost = result.cost_usd
        question = db.get(ArenaQuestion, question_id, with_for_update=True)
        if question is not None and not question.is_translated:
            setattr(question, f"text_{into}", result.text)
            question.translated_by = model_id if result.text is not None else None
            question.translation_error = f"{model_id}: {result.error}" if result.error else None
            question.translation_started_at = None
        db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Translating Arena Question %s failed", question_id)
        db.rollback()
    finally:
        db.close()
    return cost


def store_question_errors(session_factory: Callable[[], Session], ids, error: str) -> None:
    """Record on each question not translated yet why it was not."""
    db = session_factory()
    try:
        for question in db.query(ArenaQuestion).filter(
            ArenaQuestion.id.in_(ids), ArenaQuestion.text_en.is_(None), ArenaQuestion.text_bo.is_(None)
        ):
            question.translation_error = error
            question.translation_started_at = None
        db.commit()
    finally:
        db.close()


def translate_outputs(
    db: Session,
    gateway: ModelGateway,
    model_id: str,
    battle_id: uuid.UUID,
    price_caps: Optional[Mapping[str, Decimal]] = None,
) -> Optional[Decimal]:
    """Translate a ready Battle's two English outputs into Tibetan, both at
    once, and store them; or store why it failed. Does nothing for a Battle
    whose models were given the input text as typed or uploaded. Never raises.

    Args:
        price_caps: The price ceilings a funded Battle's calls run under, as
            ``GenerationSettings`` fields.

    Returns:
        What the calls cost, or None where a provider did not confirm it.
    """
    cost: Optional[Decimal] = Decimal(0)
    try:
        battle = db.get(Battle, battle_id)
        if battle is None or battle.source_text is None or battle.output_a is None or battle.output_b is None:
            return cost
        outputs: Dict[Side, str] = {side: getattr(battle, f"output_{side}") for side in SIDES}
        db.commit()
        settings = replace(TRANSLATION_SETTINGS, **(price_caps or {}))
        cost = None  # until both calls are back
        with ThreadPoolExecutor(max_workers=len(SIDES), thread_name_prefix="AnswerTranslation") as pool:
            futures = {
                side: pool.submit(_translate_output, gateway, model_id, text, settings)
                for side, text in outputs.items()
            }
            results = {side: future.result() for side, future in futures.items()}
        cost = total_cost(result.cost_usd for result in results.values())
        battle = db.get(Battle, battle_id, with_for_update=True)
        errors = [f"{side.upper()}: {result.error}" for side, result in results.items() if result.error]
        if errors:
            battle.output_translation_error = f"{model_id}: " + "; ".join(errors)
        else:
            for side, result in results.items():
                setattr(battle, f"output_{side}_translated", result.text)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Translating the outputs of Battle %s failed", battle_id)
        db.rollback()
        battle = db.get(Battle, battle_id)
        if battle is not None:
            battle.output_translation_error = f"Unexpected translation error: {exc}"
            db.commit()
    return cost


def _translate_output(gateway: ModelGateway, model_id: str, text: str, settings: GenerationSettings) -> Translated:
    # A completed empty answer remains empty in either language. Asking a
    # translator to fill it would add invented content and another charge.
    if not text.strip():
        return Translated(text=text, cost_usd=Decimal(0))
    return translate(gateway, model_id, ANSWER_PROMPT, text, settings)
