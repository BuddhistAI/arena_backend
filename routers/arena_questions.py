"""An Arena Challenge's Arena Questions: ``/arena/challenges/{id}/questions``
(admin). Adding the first question makes the server give every new Battle
there one of them, instead of the user typing the input text."""

import uuid
from typing import Annotated, List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Request, status
from sqlalchemy.orm import Session

from auth import require_signed_in_admin
from database import get_db
from models.arena_challenge import ArenaChallenge
from models.user import User
from ports.clock import Clock, get_clock
from routers.arena_challenges import arena_challenge_or_404
from schemas.arena_questions import ArenaQuestionEnglish, ArenaQuestionRead, ArenaQuestionsAdd, ArenaQuestionsTranslating
from ports.model_gateway import ModelGatewayNotConfigured, get_model_gateway
from service import arena_questions, translation
from service.arena_questions import QuestionProgress

router = APIRouter(prefix="/arena/challenges/{arena_challenge_id}/questions", tags=["arena-questions"])

db_dependency = Annotated[Session, Depends(get_db)]
admin_dependency = Annotated[User, Depends(require_signed_in_admin)]
arena_challenge_dependency = Annotated[ArenaChallenge, Depends(arena_challenge_or_404)]

translation_model_dependency = Annotated[str, Depends(translation.translation_model)]


def _translate_in_background(background_tasks: BackgroundTasks, request: Request, model_id: str, question_ids) -> None:
    """Translate the questions after the response is sent. With no inference
    provider configured, each question records that instead."""
    import database

    gateway_factory = request.app.dependency_overrides.get(get_model_gateway, get_model_gateway)
    try:
        gateway = gateway_factory()
    except ModelGatewayNotConfigured:
        gateway = None
    background_tasks.add_task(
        translation.translate_questions, database.SessionLocal, gateway, model_id, list(question_ids)
    )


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
    request: Request,
    background_tasks: BackgroundTasks,
    model_id: translation_model_dependency,
    db: db_dependency,
    admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
):
    """Append the questions, numbered after the last one, in the order
    given. From the first one on, new Battles here are given a question by
    the server and typed input text is refused. Each is then translated into
    English in the background (``text_en``, or ``translation_error``)."""
    try:
        added = arena_questions.add(db, arena_challenge, body.texts, admin, clock())
    except arena_questions.QuestionsOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_questions.InvalidQuestions as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    _translate_in_background(background_tasks, request, model_id, [q.id for q in added])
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


@router.post(
    "/translate",
    response_model=ArenaQuestionsTranslating,
    status_code=status.HTTP_202_ACCEPTED,
    responses=NOT_FOUND,
)
def translate_missing(
    request: Request,
    background_tasks: BackgroundTasks,
    db: db_dependency,
    _admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    model_id: translation_model_dependency,
):
    """Translate every question that has no English version yet (new ones,
    and ones whose translation failed), in the background."""
    ids = arena_questions.untranslated_ids(db, arena_challenge.id)
    arena_questions.clear_translation_errors(db, ids)
    _translate_in_background(background_tasks, request, model_id, ids)
    return ArenaQuestionsTranslating(translating=len(ids))


@router.patch(
    "/{question_id:uuid}",
    response_model=ArenaQuestionRead,
    responses={
        404: {"description": "No Arena Challenge has this id, or it has no question with this id."},
        400: {"description": "The English version is empty or longer than 2,000 characters."},
        409: {"description": "The Arena Challenge is Closed."},
    },
)
def set_question_english(
    body: ArenaQuestionEnglish,
    db: db_dependency,
    _admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    question_id: uuid.UUID = Path(..., description="The Arena Question's id"),
):
    """Correct a question's English version. Battles started from now on give
    it to the models; Battles already started keep what they were given."""
    try:
        question = arena_questions.set_english(db, arena_challenge, question_id, body.text_en)
    except arena_questions.QuestionsOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_questions.QuestionNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="This Arena Challenge has no such question.") from None
    except arena_questions.InvalidQuestions as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    progress = next(p for p in arena_questions.list_with_progress(db, arena_challenge.id) if p.question.id == question.id)
    return ArenaQuestionRead.from_progress(progress)
