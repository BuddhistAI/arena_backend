"""Request and response bodies of an Arena Challenge's Arena Questions."""

import datetime
import uuid
from typing import List, Optional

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
    text: str = Field(..., description="The question as uploaded, e.g. in Tibetan")
    text_en: Optional[str] = Field(
        None, description="Its English translation, given to the models instead; null until translated"
    )
    text_bo: Optional[str] = Field(
        None, description="The Tibetan translation of a question uploaded in English, in a Studio challenge"
    )
    translated_by: Optional[str] = Field(
        None, description="The translation model's id, or 'admin' once an admin edited the English"
    )
    translation_error: Optional[str] = Field(None, description="Why the last translation attempt failed")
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
            text_en=question.text_en,
            text_bo=question.text_bo,
            translated_by=question.translated_by,
            translation_error=question.translation_error,
            added_at=question.added_at,
            battles=progress.battles,
            votes=progress.votes,
        )


class ArenaQuestionEnglish(BaseModel):
    """An admin's English version of a question."""

    model_config = ConfigDict(extra="forbid")

    text_en: str = Field(..., description="1 to 2,000 characters")


class ArenaQuestionsTranslating(BaseModel):
    """Questions whose English translation has started."""

    translating: int = Field(..., description="How many questions are being translated")
