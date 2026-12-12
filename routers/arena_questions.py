"""An Arena Challenge's Arena Questions: ``/arena/challenges/{id}/questions``
(admin). Adding the first question makes the server give every new Battle
there one of them, instead of the user typing the input text."""

import uuid
from typing import Annotated, List

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from auth import require_signed_in_admin
from database import get_db
from models.arena_challenge import ArenaChallenge
from models.user import User
from ports.clock import Clock, get_clock
from routers.arena_challenges import arena_challenge_or_404
from schemas.arena_questions import ArenaQuestionRead, ArenaQuestionsAdd
from service import arena_questions
from service.arena_questions import QuestionProgress

router = APIRouter(prefix="/arena/challenges/{arena_challenge_id}/questions", tags=["arena-questions"])

db_dependency = Annotated[Session, Depends(get_db)]
admin_dependency = Annotated[User, Depends(require_signed_in_admin)]
arena_challenge_dependency = Annotated[ArenaChallenge, Depends(arena_challenge_or_404)]

NOT_FOUND = {404: {"description": "No Arena Challenge has this id."}}
CLOSED = "This Arena Challenge is Closed, so its questions cannot change."


@router.get("", response_model=List[ArenaQuestionRead], responses=NOT_FOUND)
def list_questions(db: db_dependency, _admin: admin_dependency, arena_challenge: arena_challenge_dependency):
    """The Arena Challenge's questions by number, each with how many Battles
    were given it and how many of those were voted on."""
    return [ArenaQuestionRead.from_progress(p) for p in arena_questions.list_with_progress(db, arena_challenge.id)]


@router.post(
    "",
    response_model=List[ArenaQuestionRead],
    status_code=status.HTTP_201_CREATED,
    responses={
        **NOT_FOUND,
        400: {"description": "No questions, too many, or one is empty or longer than 2,000 characters."},
        409: {"description": "The Arena Challenge is Closed."},
    },
)
def add_questions(
    body: ArenaQuestionsAdd,
    db: db_dependency,
    admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
):
    """Append the questions, numbered after the last one, in the order
    given. From the first one on, new Battles here are given a question by
    the server and typed input text is refused."""
    try:
        added = arena_questions.add(db, arena_challenge, body.texts, admin, clock())
    except arena_questions.QuestionsOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_questions.InvalidQuestions as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    return [ArenaQuestionRead.from_progress(QuestionProgress(question=q, battles=0, votes=0)) for q in added]


@router.delete(
    "/{question_id:uuid}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        404: {"description": "No Arena Challenge has this id, or it has no question with this id."},
        409: {"description": "The Arena Challenge is Closed, or a Battle was given this question."},
    },
)
def delete_question(
    db: db_dependency,
    _admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    question_id: uuid.UUID = Path(..., description="The Arena Question's id"),
):
    """Delete a question no Battle was given. The others keep their numbers."""
    try:
        arena_questions.delete(db, arena_challenge, question_id)
    except arena_questions.QuestionsOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_questions.QuestionNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="This Arena Challenge has no such question.") from None
    except arena_questions.QuestionUsed:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="A Battle was given this question, so it cannot be deleted."
        ) from None
