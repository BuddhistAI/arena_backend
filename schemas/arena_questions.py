"""Request and response bodies of an Arena Challenge's Arena Questions."""

import datetime
import uuid
from typing import List

from pydantic import BaseModel, ConfigDict, Field

from service.arena_questions import MAX_QUESTIONS_PER_ADD, QuestionProgress


class ArenaQuestionsAdd(BaseModel):
    """Questions to append, in order. Each is checked by the Arena Questions
    module, so an empty or too-long one answers 400, not 422."""

    model_config = ConfigDict(extra="forbid")

    # Not stripped: the models get each question exactly as written.
    texts: List[str] = Field(
        ..., description=f"The questions, 1 to {MAX_QUESTIONS_PER_ADD}, each 1 to 2,000 characters"
    )


class ArenaQuestionRead(BaseModel):
    """An Arena Question and how far its battling has got."""

    id: uuid.UUID
    number: int = Field(..., description="1, 2, 3… in the order added; a deleted question leaves a gap")
    text: str
    added_at: datetime.datetime
    battles: int = Field(..., description="Battles given this question, Failed Battles aside")
    votes: int = Field(..., description="Of those, the ones voted on")

    @classmethod
    def from_progress(cls, progress: QuestionProgress) -> "ArenaQuestionRead":
        question = progress.question
        return cls(
            id=question.id,
            number=question.number,
            text=question.text,
            added_at=question.added_at,
            battles=progress.battles,
            votes=progress.votes,
        )
