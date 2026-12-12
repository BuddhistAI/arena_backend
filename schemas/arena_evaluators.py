"""Request and response bodies of an Arena Challenge's Arena Evaluators."""

import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from service.arena_evaluators import Evaluator

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class EvaluatorAdd(BaseModel):
    """A signed-up user to add, by username or email (case ignored)."""

    model_config = ConfigDict(extra="forbid")

    user: NonEmpty = Field(..., description="The user's username or email, e.g. 'evaluator04' or 'evaluator04@example.org'")


class EvaluatorRead(BaseModel):
    """One Arena Evaluator, for admins."""

    user_id: str
    username: str
    email: str
    added_by: str
    added_at: datetime.datetime
    votes: int = Field(..., description="Votes they have cast in this Arena Challenge")

    @classmethod
    def from_evaluator(cls, evaluator: Evaluator) -> "EvaluatorRead":
        return cls(
            user_id=evaluator.user.id,
            username=evaluator.user.username,
            email=evaluator.user.email,
            added_by=evaluator.added_by,
            added_at=evaluator.added_at,
            votes=evaluator.votes,
        )
