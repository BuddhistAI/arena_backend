"""Request and response bodies of a Battle's response notes."""

import datetime
import uuid
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from models.battle import Side
from models.battle_response_note import BattleResponseNote, ResponseVersion

COMMENT_MAX_CHARACTERS = 2000
"""The longest comment a response note may have."""

# The column is a 32-bit integer.
_MAX_OFFSET = 2**31 - 1

Comment = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COMMENT_MAX_CHARACTERS)
]


class ResponseNoteCreate(BaseModel):
    """A comment on some words of one response."""

    model_config = ConfigDict(extra="forbid")

    side: Side = Field(..., description="a (Response A) or b (Response B)")
    version: ResponseVersion = Field(
        ..., description="original (the model's own text) or translated (its translation)"
    )
    start_offset: int = Field(
        ..., ge=0, le=_MAX_OFFSET, description="Where the words start in that text, counted in Unicode characters"
    )
    end_offset: int = Field(..., ge=1, le=_MAX_OFFSET, description="Where they end, that position excluded")
    comment: Comment = Field(..., description=f"1 to {COMMENT_MAX_CHARACTERS} characters")


class ResponseNoteUpdate(BaseModel):
    """A note's new comment."""

    model_config = ConfigDict(extra="forbid")

    comment: Comment = Field(..., description=f"1 to {COMMENT_MAX_CHARACTERS} characters")


class ResponseNoteRead(BaseModel):
    id: uuid.UUID
    side: Side
    version: ResponseVersion
    start_offset: int
    end_offset: int
    quote: str = Field(..., description="The selected words, as the stored response has them")
    comment: str
    edited_after_battle: bool = Field(
        ..., description="Whether the comment was changed after the Battle was voted on or skipped"
    )
    created_at: datetime.datetime
    updated_at: datetime.datetime


class ResponseNoteAdminRead(ResponseNoteRead):
    comment_before_edit: Optional[str] = Field(
        None, description="The comment at the Vote or the Skip, where it was changed afterwards"
    )


def note_read(note: BattleResponseNote) -> ResponseNoteRead:
    return ResponseNoteRead(**_fields(note))


def note_admin_read(note: BattleResponseNote) -> ResponseNoteAdminRead:
    return ResponseNoteAdminRead(**_fields(note), comment_before_edit=note.comment_before_edit)


def _fields(note: BattleResponseNote) -> dict:
    return dict(
        id=note.id,
        side=note.side,
        version=note.version,
        start_offset=note.start_offset,
        end_offset=note.end_offset,
        quote=note.quote,
        comment=note.comment,
        edited_after_battle=note.comment_before_edit is not None,
        created_at=note.created_at,
        updated_at=note.updated_at,
    )
