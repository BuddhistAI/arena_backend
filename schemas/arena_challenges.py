"""Request and response bodies of the Zero-shot Arena's Arena Challenges."""

import datetime
import uuid
from typing import Annotated, List, Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from models.arena_challenge import ArenaChallengeAccess, ArenaChallengeStatus, ArenaChallengeType
from ports.model_gateway import Completion
from schemas.model_usage import UsageRead
from schemas.platform import HumanConfiguration

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

DESCRIPTION_MAX_CHARACTERS = 300
"""The longest description an Arena Challenge's card shows."""

Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=DESCRIPTION_MAX_CHARACTERS)]
"""A card description; an empty one means none."""

MIN_STARTING_MODELS = 2
"""A Battle needs two different Arena Models, so a new Arena Challenge
starts with at least this many in its Arena Model Pool."""


SkillFileRole = Literal["instructions", "reference", "script", "skipped"]


class SkillFileRead(BaseModel):
    """One file of a skill folder and what importing it does with it."""

    path: str = Field(..., description="Relative to the skill's folder")
    size: int
    role: SkillFileRole = Field(
        ...,
        description="'instructions' (SKILL.md: the prompt), 'reference' (added to the prompt), 'script' "
        "(kept, for models to run if the Arena Challenge lets them) or 'skipped' (see note)",
    )
    note: Optional[str] = None


class SkillPreviewRead(BaseModel):
    """What creating an Arena Challenge from this zip would use. Nothing is
    stored."""

    file_name: str = Field(..., description="The uploaded zip's name")
    sha256: str = Field(..., description="The SHA-256 of the uploaded zip")
    name: Optional[str] = Field(None, description="From SKILL.md's frontmatter")
    description: Optional[str] = Field(None, description="From SKILL.md's frontmatter")
    license: Optional[str] = Field(None, description="From SKILL.md's frontmatter")
    prompt: str = Field(..., description="The Arena Prompt it makes: SKILL.md, then its reference files")
    files: List[SkillFileRead]
    runnable_scripts: List[str] = Field(
        ...,
        description="The scripts models could run (.py, .sh, .js). Empty: ``scripts_enabled`` would be refused",
    )


class ArenaChallengeSkillRead(BaseModel):
    """Where an Arena Challenge's Arena Prompt comes from: an uploaded zip
    (``file_name`` and ``sha256``), or a folder on GitHub at one commit
    (``url`` to ``commit_sha``). The other's fields are null."""

    file_name: Optional[str] = None
    sha256: Optional[str] = None
    url: Optional[str] = None
    owner: Optional[str] = None
    repo: Optional[str] = None
    path: Optional[str] = None
    ref: Optional[str] = None
    commit_sha: Optional[str] = None
    name: Optional[str] = None
    license: Optional[str] = None
    files: List[SkillFileRead] = []


class ArenaChallengeFields(BaseModel):
    """A new Arena Challenge, all but where its Arena Prompt comes from. The
    type, the languages and the Arena Prompt are fixed from here on
    (ADR 0002)."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    name: NonEmpty = Field(..., description="Display name, e.g. 'Tibetan to English'")
    type: ArenaChallengeType = Field(
        ArenaChallengeType.TRANSLATION,
        description="What the models do with a Battle's input text: 'translation' (the default) or "
        "'question_answer' (users type questions, the models answer them)",
    )
    source_language: NonEmpty = Field(
        ..., description="Language code of the input text (the text to translate, or the question), e.g. 'bo'"
    )
    target_language: NonEmpty = Field(
        ...,
        description="Language code of the outputs (the translations, or the answers), e.g. 'en'; for "
        "question answering it may equal the source language",
    )
    description: Optional[Description] = Field(
        None,
        description=f"One short line for its Human Eval card, at most {DESCRIPTION_MAX_CHARACTERS} characters, "
        "e.g. 'Emptiness, dependent origination and the two truths.' Optional; can change later.",
    )
    access: ArenaChallengeAccess = Field(
        ArenaChallengeAccess.OPEN,
        description="Who may start Battles: 'open' (the default: anyone signed in) or 'evaluators' (only "
        "the Arena Evaluators an admin adds afterwards, and admins). Can be changed later.",
    )
    model_ids: List[NonEmpty] = Field(
        ...,
        description=f"Arena ids of at least {MIN_STARTING_MODELS} different text models from the model list: the "
        "Arena Model Pool it starts with",
    )

    @field_validator("model_ids")
    @classmethod
    def _distinct_models(cls, model_ids: List[str]) -> List[str]:
        return list(dict.fromkeys(model_ids))


class ArenaChallengeCreate(ArenaChallengeFields):
    """A new Arena Challenge with an Arena Prompt an admin wrote."""

    configurations: Optional[List[HumanConfiguration]] = Field(None, min_length=2, max_length=20)
    model_ids: List[NonEmpty] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_pool(self):
        if not self.configurations and len(self.model_ids) < MIN_STARTING_MODELS:
            raise ValueError(f"Pick at least {MIN_STARTING_MODELS} different Arena Models.")
        return self

    # Not stripped: the Arena Prompt is given to the models exactly as written.
    prompt: str = Field(..., min_length=1, description="The Arena Prompt: the system message of every Battle")


class ArenaChallengeFromSkill(ArenaChallengeFields):
    """A new Arena Challenge whose Arena Prompt a skill makes; the skill
    itself is sent next to it."""

    @field_validator("model_ids")
    @classmethod
    def _check_pool(cls, ids: List[str]) -> List[str]:
        if len(ids) < MIN_STARTING_MODELS:
            raise ValueError(f"Pick at least {MIN_STARTING_MODELS} different Arena Models.")
        return ids

    scripts_enabled: bool = Field(
        False,
        description="Let the models of every Battle run the skill's scripts in a sandbox. Needs a skill "
        "with scripts and starting models that support tools; can never be changed afterwards",
    )


class ArenaChallengeRename(BaseModel):
    """The changes an Arena Challenge accepts: its name and its description,
    one or both. Any other field, such as the type, the prompt or a
    language, is refused with 422."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[NonEmpty] = Field(None, description="The new display name")
    description: Optional[Description] = Field(
        None, description="The new card description; an empty string removes it"
    )

    @model_validator(mode="after")
    def _something_to_change(self) -> "ArenaChallengeRename":
        if self.name is None and self.description is None:
            raise ValueError("Send a new name or description.")
        return self


class ArenaChallengeRead(BaseModel):
    """An Arena Challenge as anyone may read it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    type: ArenaChallengeType
    source_language: str
    target_language: str
    prompt: str
    skill: Optional[ArenaChallengeSkillRead] = Field(
        None,
        validation_alias=AliasChoices("skill", "skill_source"),
        description="The skill the Arena Prompt comes from; null for a prompt an admin wrote",
    )
    scripts_enabled: bool = Field(False, description="Whether its Battles' models may run the skill's scripts")
    description: Optional[str] = None
    status: ArenaChallengeStatus
    access: ArenaChallengeAccess
    can_battle: bool = Field(
        True,
        description="Whether the user asking may start Battles here as far as its access goes (anonymous "
        "visitors: true for 'open' ones). The Arena page shows only these.",
    )
    created_by: str
    created_at: datetime.datetime
    closed_at: Optional[datetime.datetime] = None
    battle_count: int = Field(0, description="Battles voted on in it, by anyone")
    question_count: int = Field(
        0,
        description="How many Arena Questions it has. 0: users type the input text; more: the server gives "
        "each Battle one of these questions",
    )


class ArenaChallengeAccessChange(BaseModel):
    """Open an Arena Challenge to anyone signed in, or restrict it to its
    Arena Evaluators."""

    model_config = ConfigDict(extra="forbid")

    access: ArenaChallengeAccess


class TryPrompt(BaseModel):
    """A draft Arena Prompt to run once on one Arena Model with sample text."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    model_id: NonEmpty = Field(..., description="The Arena Model's id, e.g. openai/gpt-5 or monlam/melong-2.8")
    # Neither is stripped: the model gets them exactly as a Battle would.
    prompt: str = Field(..., min_length=1, description="The draft Arena Prompt (the system message)")
    text: str = Field(..., min_length=1, description="Sample input text (the user message)")


class TryPromptRead(BaseModel):
    """The model's output for the sample text, and what the call used."""

    output: str
    usage: UsageRead

    @classmethod
    def from_completion(cls, completion: Completion) -> "TryPromptRead":
        return cls(output=completion.output, usage=UsageRead.from_usage(completion.usage))
