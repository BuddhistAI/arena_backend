"""Request and response bodies of the Zero-shot Arena's Arena Challenges."""

import datetime
import uuid
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from models.zero_shot_arena_challenge import ArenaChallengeStatus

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
