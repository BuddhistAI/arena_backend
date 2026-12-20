"""Battle: one comparison in the Zero-shot Arena (see GLOSSARY.md, RFC 4).

A signed-in user's input text (a text to translate, or a question, by the
Arena Challenge's type), given to two different Arena Models (Model A and
Model B) with the Arena Challenge's Arena Prompt, then voted on once by that
user.

States: ``generating`` → ``ready`` → ``voted``, or ``generating`` →
``failed``, or ``generating``/``ready`` → ``skipped``. An Open Battle is ``generating`` or ``ready``.

A Battle where a model still gave no visible answer after one retry goes
``generating`` → ``voted`` without its starter: the model with no answer
loses (both are poor if neither answered), ``auto_result`` says why, and it
is not counted as the starter's Vote.
"""

import enum
import uuid
from typing import Literal, Optional, Sequence, Tuple

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    PrimaryKeyConstraint,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy import func, select
from sqlalchemy.orm import column_property, relationship

from database import Base
from models.arena_challenge import ArenaChallenge
from models.columns import EnumString, one_of
from ports.model_gateway import Citation, Usage

INPUT_TEXT_MAX_CHARACTERS = 2000

Side = Literal["a", "b"]
"""Model A's or Model B's side of a Battle; it names that side's columns."""
SIDES: Tuple[Side, Side] = ("a", "b")
"""The longest input text a Battle accepts."""


class BattleStatus(str, enum.Enum):
    GENERATING = "generating"
    READY = "ready"
    VOTED = "voted"
    FAILED = "failed"
    # Its starter moved on without voting (generating or ready). No Rating
    # moves; it counts toward the Daily Battle Limit like any started Battle.
    SKIPPED = "skipped"


OPEN_BATTLE_STATUSES = (BattleStatus.GENERATING, BattleStatus.READY)
"""An Open Battle is one of these: its user must vote before starting
another."""


OPEN_BATTLE_PER_USER_INDEX = "uq_battle_open_per_user"
"""The partial unique index that allows each user one Open Battle."""


AUTO_NO_VISIBLE_ANSWER = "no_visible_answer"
"""``Battle.auto_result`` of a Battle decided because a model gave no visible
answer."""


class VoteResult(str, enum.Enum):
    """What the user voted: A is better, B is better, a tie, or both bad."""

    A = "a"
    B = "b"
    DRAW = "draw"
    BOTH_WORST = "both_worst"


class Battle(Base):
    __tablename__ = "battle"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_battle"),
        CheckConstraint(one_of("status", BattleStatus), name="ck_battle_status"),
        CheckConstraint(one_of("result", VoteResult), name="ck_battle_result"),
        CheckConstraint("model_a <> model_b", name="ck_battle_two_models"),
        # The Daily Battle Limit counts a user's Battles by day.
        Index("ix_battle_user_created_at", "user_id", "created_at"),
        # Picking the next question counts Battles per question.
        Index("ix_battle_question_id", "question_id"),
        # One Open Battle per user, even if a start skipped the API's check.
        Index(
            OPEN_BATTLE_PER_USER_INDEX,
            "user_id",
            unique=True,
            postgresql_where=text(one_of("status", OPEN_BATTLE_STATUSES)),
            sqlite_where=text(one_of("status", OPEN_BATTLE_STATUSES)),
        ),
    )

    id = Column(UUID(as_uuid=True), default=uuid.uuid4, nullable=False)
    # Not cascading: an Arena Challenge with Battles cannot be deleted.
    arena_challenge_id = Column(
        UUID(as_uuid=True),
        ForeignKey("arena_challenge.id", name="fk_battle_arena_challenge"),
        nullable=False,
    )
    user_id = Column(String, ForeignKey("user.id", name="fk_battle_user"), nullable=False)
    # The Arena Question the Battle was given, in an Arena Challenge with
    # Arena Questions; null where users type the input text. Not cascading:
    # a question a Battle used cannot be deleted. ``input_text`` holds its
    # text as it was when the Battle started.
    question_id = Column(
        UUID(as_uuid=True), ForeignKey("arena_question.id", name="fk_battle_question"), nullable=True
    )
    # What both models were given: the typed text, or the question (its
    # English translation where it has one).
    input_text = Column(String, nullable=False)
    # The question as uploaded, where the models were given its English
    # translation instead; null otherwise. Such a Battle's models answer in
    # English and their answers are translated back for the evaluators.
    source_text = Column(String, nullable=True)
    model_a = Column(String, ForeignKey("arena_model.id", name="fk_battle_model_a"), nullable=False)
    model_b = Column(String, ForeignKey("arena_model.id", name="fk_battle_model_b"), nullable=False)
    # Effective per-side generation settings at start; null on legacy rows.
    # Admin audit only: never exposed while a human vote is blind.
    generation_settings = Column(JSON, nullable=True)
    execution = Column(JSON)
    # What each side ran, where the models may run the skill's scripts:
    # {"a": [...], "b": [...]}, each call as ``service.script_tool`` records
    # it. Null where they may not, and until the Battle is generated.
    script_runs = Column(JSON, nullable=True)
    output_a = Column(String, nullable=True)
    output_b = Column(String, nullable=True)
    # The web pages each side's answer cites, where its model searched the
    # web: {"a": [{"url", "title"}, ...], "b": [...]}. Null until generated,
    # and where neither side cited a page. Admins only, like the settings.
    citations = Column(JSON, nullable=True)
    # Each output translated into the source text's language (one translation
    # model, both sides alike), once the Battle is ready; null until then,
    # and always where ``source_text`` is null.
    output_a_translated = Column(String, nullable=True)
    output_b_translated = Column(String, nullable=True)
    # Why translating the outputs failed; null otherwise.
    output_translation_error = Column(String, nullable=True)
    status = Column(EnumString(BattleStatus), nullable=False, default=BattleStatus.GENERATING)
    result = Column(EnumString(VoteResult), nullable=True)
    # The evaluator's note on the two outputs (a reason, a correction, a
    # text reference), given with the Vote or the Skip; null without one.
    note = Column(String, nullable=True)
    # Why generation failed; for admins only (it can name the models).
    error_message = Column(String, nullable=True)
    # Why the result was set without a voter: ``no_visible_answer`` where a
    # model still gave no visible answer after one retry; null for a Vote.
    auto_result = Column(String, nullable=True)
    # Each side's finish reason per model call, retry included, e.g.
    # {"a": ["length", "stop"], "b": ["stop"]}, as the provider reported it
    # (null where it did not). Admins only, like the usage.
    finish_reasons = Column(JSON, nullable=True)
    # What each side's model call used (see ``Usage``), null until it answered.
    prompt_tokens_a = Column(Integer, nullable=True)
    completion_tokens_a = Column(Integer, nullable=True)
    cost_usd_a = Column(Numeric, nullable=True)
    served_model_a = Column(String, nullable=True)
    provider_a = Column(String, nullable=True)
    prompt_tokens_b = Column(Integer, nullable=True)
    completion_tokens_b = Column(Integer, nullable=True)
    cost_usd_b = Column(Numeric, nullable=True)
    served_model_b = Column(String, nullable=True)
    provider_b = Column(String, nullable=True)
    # Naive UTC from the clock port.
    created_at = Column(DateTime, nullable=False)
    voted_at = Column(DateTime, nullable=True)

    arena_model_a = relationship("ArenaModel", foreign_keys=[model_a])
    arena_model_b = relationship("ArenaModel", foreign_keys=[model_b])
    question = relationship("ArenaQuestion")
    # The Battle's starter (the evaluator).
    user = relationship("User")

    def usage(self, side: Side) -> Optional[Usage]:
        """What ``side`` used, or None before it answered."""
        if getattr(self, f"prompt_tokens_{side}") is None:
            return None
        return Usage(
            prompt_tokens=getattr(self, f"prompt_tokens_{side}"),
            completion_tokens=getattr(self, f"completion_tokens_{side}"),
            cost_usd=getattr(self, f"cost_usd_{side}"),
            served_model=getattr(self, f"served_model_{side}"),
            provider=getattr(self, f"provider_{side}"),
        )

    def record_side(self, side: Side, output: str, usage: Usage, citations: Sequence[Citation] = ()) -> None:
        """Store ``side``'s output, what its call used, and the web pages it
        cites, if any."""
        setattr(self, f"output_{side}", output)
        if citations:
            self.citations = {**(self.citations or {}),
                              side: [{"url": cited.url, "title": cited.title} for cited in citations]}
        setattr(self, f"prompt_tokens_{side}", usage.prompt_tokens)
        setattr(self, f"completion_tokens_{side}", usage.completion_tokens)
        setattr(self, f"cost_usd_{side}", usage.cost_usd)
        setattr(self, f"served_model_{side}", usage.served_model)
        setattr(self, f"provider_{side}", usage.provider)



ArenaChallenge.battle_count = column_property(
    select(func.count(Battle.id))
    .where(Battle.arena_challenge_id == ArenaChallenge.id, Battle.status == BattleStatus.VOTED)
    .correlate_except(Battle)
    .scalar_subquery()
)
"""How many Battles in the Arena Challenge have been voted on, by anyone: the
"N battles" on its Human Eval card."""
