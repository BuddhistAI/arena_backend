"""Request and response bodies of the Zero-shot Arena's Arena Challenges."""

import datetime
import uuid
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from models.zero_shot_arena_challenge import ArenaChallengeStatus
from ports.model_gateway import Completion, Usage

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ArenaChallengeCreate(BaseModel):
    """A new Arena Challenge. The languages and the Arena Prompt are fixed
    from here on (ADR 0002)."""

    model_config = ConfigDict(extra="forbid")

    name: NonEmpty = Field(..., description="Display name, e.g. 'Tibetan to English'")
    source_language: NonEmpty = Field(..., description="Language code of the input text, e.g. 'bo'")
    target_language: NonEmpty = Field(..., description="Language code of the translations, e.g. 'en'")
    # Not stripped: the Arena Prompt is given to the models exactly as written.
    prompt: str = Field(..., min_length=1, description="The Arena Prompt: the system message of every Battle")


class ArenaChallengeRename(BaseModel):
    """The only change an Arena Challenge accepts. Any other field, such as
    the prompt or a language, is refused with 422."""

    model_config = ConfigDict(extra="forbid")

    name: NonEmpty = Field(..., description="The new display name")


class ArenaChallengeRead(BaseModel):
    """An Arena Challenge as anyone may read it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    source_language: str
    target_language: str
    prompt: str
    status: ArenaChallengeStatus
    created_by: str
    created_at: datetime.datetime
    closed_at: Optional[datetime.datetime] = None


class TryPrompt(BaseModel):
    """A draft Arena Prompt to run once on one Arena Model with sample text."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    model_id: NonEmpty = Field(..., description="The Arena Model's OpenRouter id, e.g. openai/gpt-5")
    # Neither is stripped: the model gets them exactly as a Battle would.
    prompt: str = Field(..., min_length=1, description="The draft Arena Prompt (the system message)")
    text: str = Field(..., min_length=1, description="Sample input text (the user message)")


class UsageRead(BaseModel):
    """What one model call used, as OpenRouter accounted it."""

    prompt_tokens: int
    completion_tokens: int
    cost_usd: str = Field(..., description="What OpenRouter charged, in USD, as a decimal")
    served_model: str = Field(..., description="The model that actually answered")
    provider: str = Field(..., description="The provider OpenRouter routed the call to")

    @classmethod
    def from_usage(cls, usage: Usage) -> "UsageRead":
        return cls(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cost_usd=format(usage.cost_usd.normalize(), "f"),
            served_model=usage.served_model,
            provider=usage.provider,
        )


class TryPromptRead(BaseModel):
    """The model's output for the sample text, and what the call used."""

    output: str
    usage: UsageRead

    @classmethod
    def from_completion(cls, completion: Completion) -> "TryPromptRead":
        return cls(output=completion.output, usage=UsageRead.from_usage(completion.usage))
