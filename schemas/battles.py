"""Request and response bodies of the Zero-shot Arena's Battles.

``battle_read(battle, viewer)`` is the one way a Battle leaves
the API: its starter sees no model ids or names, usage or error until the
Battle is voted on (the Vote's answer reveals them too); admins always see
everything, as in their Battle oversight list.
"""

import datetime
import uuid
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from models.arena_model import ArenaModel
from models.battle import Battle, BattleStatus, Side, VoteResult
from models.user import ADMIN_ROLE, User
from schemas.model_usage import UsageRead
from schemas.response_notes import ResponseNoteAdminRead, ResponseNoteRead, note_admin_read, note_read


class BattleStart(BaseModel):
    """A Battle to start. The input text is checked by the Battle module, so
    a missing, empty or too-long text answers 400, not 422."""

    model_config = ConfigDict(extra="forbid")

    arena_challenge_id: uuid.UUID = Field(..., description="The Live Arena Challenge to battle in")
    input_text: Optional[str] = Field(
        None,
        description="The text to translate or the question to answer, 1 to 2,000 characters. Leave it out in "
        "an Arena Challenge with Arena Questions: the server picks the question.",
    )


class BattleStarted(BaseModel):
    """The answer to a start: the Battle is queued for generation."""

    id: uuid.UUID
    status: BattleStatus


def utc_timestamp(moment: datetime.datetime) -> str:
    """A naive UTC time as ``YYYY-MM-DDTHH:MM:SSZ``, as the daily Submission
    limit gives its reset time."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class BattleQuotaRead(BaseModel):
    """The user's Daily Battle Limit today. Admins are ``exempt``: never
    refused, whatever ``used`` says."""

    limit: int = Field(..., description="Battles a user may start per UTC day")
    used: int = Field(..., description="Battles started today, Failed Battles aside")
    remaining: int = Field(..., description="Battles left today, never below 0")
    resets_at: str = Field(..., description="When the count resets: the next 00:00 UTC")
    exempt: bool = Field(..., description="True for admins, who have no limit")

    @classmethod
    def from_quota(cls, quota) -> "BattleQuotaRead":
        return cls(
            limit=quota.limit,
            used=quota.used,
            remaining=quota.remaining,
            resets_at=utc_timestamp(quota.resets_at),
            exempt=quota.exempt,
        )


NOTE_MAX_CHARACTERS = 2000
"""The longest note an evaluator may give with a Vote or a Skip."""

Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=NOTE_MAX_CHARACTERS)]


class BattleVote(BaseModel):
    """A Vote: "a" (A is better), "b" (B is better), "draw" (Tie) or
    "both_worst" (Both bad)."""

    model_config = ConfigDict(extra="forbid")

    result: VoteResult = Field(..., description="a, b, draw or both_worst")
    note: Optional[Note] = Field(
        None, description=f"Optional note on the outputs, at most {NOTE_MAX_CHARACTERS} characters"
    )

    @field_validator("note")
    @classmethod
    def _empty_note_is_none(cls, note: Optional[str]) -> Optional[str]:
        return note or None


class BattleSkip(BaseModel):
    """Move on from an Open Battle without voting, optionally with a note."""

    model_config = ConfigDict(extra="forbid")

    note: Optional[Note] = Field(
        None, description=f"Optional note, e.g. why it was skipped, at most {NOTE_MAX_CHARACTERS} characters"
    )

    @field_validator("note")
    @classmethod
    def _empty_note_is_none(cls, note: Optional[str]) -> Optional[str]:
        return note or None


class BattleModelRead(BaseModel):
    """One side's Arena Model, revealed once the Battle is voted on."""

    id: str
    display_name: str
    configuration: Optional[dict] = None


class ScriptRunRead(BaseModel):
    """One call a model made to run a script of the skill: what came out, or
    why it was refused (then nothing ran)."""

    script: str
    input: str = Field(..., description="What the script got on stdin")
    stdout: str = ""
    stderr: str = ""
    exit_code: Optional[int] = None
    timed_out: bool = False
    truncated: bool = Field(False, description="Whether the output was too long and was cut")
    seconds: Optional[float] = None
    refused: Optional[str] = None


OutputTranslation = Literal["pending", "done", "failed"]


class BattleRead(BaseModel):
    """A Battle as its starter sees it. The models stay hidden (null) until
    the Battle is voted on; outputs are there once it is ready."""

    id: uuid.UUID
    arena_challenge_id: uuid.UUID
    question_id: Optional[uuid.UUID] = Field(
        None, description="The Arena Question the Battle was given; null where the user typed the input text"
    )
    question_number: Optional[int] = Field(None, description="That question's number in its Arena Challenge")
    question_details: Optional[Dict[str, Any]] = Field(
        None,
        description="What voters see about that question, e.g. its text_reference, topic and question_type; "
        "null when it has none. The models are never given it",
    )
    input_text: str = Field(..., description="What both models were given")
    source_text: Optional[str] = Field(
        None,
        description="The question as uploaded, where the models were given its English translation "
        "(input_text) instead; null otherwise",
    )
    status: BattleStatus
    output_a: Optional[str] = None
    output_b: Optional[str] = None
    script_runs_a: Optional[List[ScriptRunRead]] = Field(
        None,
        description="The scripts Model A ran, in order, once the outputs are there; null where models may "
        "not run the skill's scripts. Where each side has its own skill, only admins get them: they would "
        "tell the two apart",
    )
    script_runs_b: Optional[List[ScriptRunRead]] = Field(None, description="The same for Model B")
    output_translation: Optional[OutputTranslation] = Field(
        None,
        description="Where both outputs are translated back into the source text's language: pending, "
        "done or failed; null for a Battle without a source text, or before its outputs are there",
    )
    output_a_translated: Optional[str] = None
    output_b_translated: Optional[str] = None
    model_a: Optional[BattleModelRead] = None
    model_b: Optional[BattleModelRead] = None
    names_hidden: bool = Field(
        False, description="True where the models are named only when the test is closed, not after the Vote"
    )
    result: Optional[VoteResult] = None
    note: Optional[str] = Field(None, description="The evaluator's note, given with the Vote or the Skip")
    response_notes: List[ResponseNoteRead] = Field(
        default_factory=list, description="The evaluator's notes on words they selected in the responses"
    )
    created_at: datetime.datetime
    voted_at: Optional[datetime.datetime] = None
    auto_result: Optional[str] = Field(
        None,
        description="Why the result was set without the starter's Vote: no_visible_answer where a model still "
        "gave no visible answer after one retry (it loses; both are poor if neither answered); null for a Vote",
    )


class BattleAdminRead(BattleRead):
    """A Battle as an admin sees it: models, usage and error always."""

    user_id: str
    response_notes: List[ResponseNoteAdminRead] = Field(
        default_factory=list, description="The same notes, each with the comment it had before a later change"
    )
    evaluator_name: Optional[str] = Field(
        None,
        description="The starter's display name: first and last name, else username, else email",
    )
    error_message: Optional[str] = None
    output_translation_error: Optional[str] = None
    usage_a: Optional[UsageRead] = None
    usage_b: Optional[UsageRead] = None
    generation_settings: Optional[dict] = Field(None, description="Saved per-side generation settings; null for legacy battles")
    finish_reasons: Optional[dict] = Field(
        None, description="Each side's finish reason per model call, retry included, e.g. {\"a\": [\"length\", \"stop\"]}")
    citations: Optional[dict] = Field(None, description="Web pages each side's answer cites, where its model searched the web")


_SHOWS_OUTPUTS = (BattleStatus.READY, BattleStatus.VOTED, BattleStatus.SKIPPED)


def battle_read(battle: Battle, viewer: User, *, names_hidden: bool = False) -> Union[BattleRead, BattleAdminRead]:
    """``battle`` as ``viewer`` (its starter or an admin) may see it.
    ``names_hidden``: do not name the models to its starter, even after the Vote."""
    if viewer.role != ADMIN_ROLE:
        return starter_read(battle, names_hidden=names_hidden)
    return BattleAdminRead(
        **_fields(battle, show_models=True, show_outputs=True, show_scripts=True),
        response_notes=[note_admin_read(note) for note in battle.response_notes],
        user_id=battle.user_id,
        evaluator_name=display_name(battle.user),
        error_message=battle.error_message,
        output_translation_error=battle.output_translation_error,
        usage_a=_usage(battle, "a"),
        usage_b=_usage(battle, "b"),
        generation_settings=battle.generation_settings,
        finish_reasons=battle.finish_reasons,
        citations=battle.citations,
    )


def display_name(user: Optional[User]) -> Optional[str]:
    """``user``'s first and last name, else username, else email; None
    without a user."""
    if user is None:
        return None
    full = " ".join(part.strip() for part in (user.first_name, user.last_name) if part and part.strip())
    return full or user.username or user.email or None


def starter_read(battle: Battle, *, names_hidden: bool = False) -> BattleRead:
    """``battle`` as its starter sees it, whoever reads it. The Open Battle
    endpoint answers with this for admins too, so the Arena page stays blind
    until the Vote."""
    return BattleRead(
        **_fields(
            battle,
            show_models=battle.status is BattleStatus.VOTED and not names_hidden,
            show_outputs=battle.status in _SHOWS_OUTPUTS,
            show_scripts=battle.status in _SHOWS_OUTPUTS and not battle.execution,
        ),
        response_notes=[note_read(note) for note in battle.response_notes],
        names_hidden=names_hidden,
    )


def _fields(battle: Battle, *, show_models: bool, show_outputs: bool, show_scripts: bool) -> dict:
    return dict(
        id=battle.id,
        arena_challenge_id=battle.arena_challenge_id,
        question_id=battle.question_id,
        question_number=battle.question.number if battle.question is not None else None,
        question_details=battle.question.details if battle.question is not None else None,
        input_text=battle.input_text,
        source_text=battle.source_text,
        status=battle.status,
        output_a=battle.output_a if show_outputs else None,
        output_b=battle.output_b if show_outputs else None,
        script_runs_a=(battle.script_runs or {}).get("a") if show_scripts else None,
        script_runs_b=(battle.script_runs or {}).get("b") if show_scripts else None,
        output_translation=_output_translation(battle) if show_outputs else None,
        output_a_translated=battle.output_a_translated if show_outputs else None,
        output_b_translated=battle.output_b_translated if show_outputs else None,
        model_a=_model(battle.arena_model_a, (battle.execution or {}).get("a")) if show_models else None,
        model_b=_model(battle.arena_model_b, (battle.execution or {}).get("b")) if show_models else None,
        result=battle.result,
        note=battle.note,
        created_at=battle.created_at,
        voted_at=battle.voted_at,
        auto_result=battle.auto_result,
    )


def _output_translation(battle: Battle) -> Optional[str]:
    # A Battle decided without a voter is not translated.
    if battle.source_text is None or battle.output_a is None or battle.output_b is None or battle.auto_result:
        return None
    if battle.output_translation_error is not None:
        return "failed"
    return "done" if battle.output_a_translated is not None else "pending"


def _model(model: ArenaModel, configuration=None) -> BattleModelRead:
    return BattleModelRead(id=model.id, display_name=model.display_name, configuration=configuration)


def _usage(battle: Battle, side: Side) -> Optional[UsageRead]:
    usage = battle.usage(side)
    return None if usage is None else UsageRead.from_usage(usage)
