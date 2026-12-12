"""An Arena Challenge's Arena Evaluators: ``/arena/challenges/{id}/evaluators``
(admin). User ids are Auth0 ids such as ``auth0|abc``, so the route that
takes one uses a ``:path`` parameter."""

from typing import Annotated, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from auth import require_signed_in_admin
from database import get_db
from models.arena_challenge import ArenaChallenge
from models.user import User
from ports.clock import Clock, get_clock
from routers.arena_challenges import arena_challenge_or_404
from schemas.arena_evaluators import EvaluatorAdd, EvaluatorRead
from service import arena_evaluators

router = APIRouter(prefix="/arena/challenges/{arena_challenge_id}/evaluators", tags=["arena evaluators"])

db_dependency = Annotated[Session, Depends(get_db)]
admin_dependency = Annotated[User, Depends(require_signed_in_admin)]
arena_challenge_dependency = Annotated[ArenaChallenge, Depends(arena_challenge_or_404)]

NOT_ADMIN = {403: {"description": "The signed-in user is not an admin."}}
NOT_FOUND = {404: {"description": "No Arena Challenge has this id."}}
CLOSED = "This Arena Challenge is Closed, so its Arena Evaluators cannot change."


@router.get("", response_model=List[EvaluatorRead], responses={**NOT_ADMIN, **NOT_FOUND})
def list_evaluators(db: db_dependency, _admin: admin_dependency, arena_challenge: arena_challenge_dependency):
    """The users who may start Battles here while its access is
    ``evaluators``, by when they were added, with their Votes here."""
    return [EvaluatorRead.from_evaluator(e) for e in arena_evaluators.list_evaluators(db, arena_challenge.id)]


@router.post(
    "",
    response_model=EvaluatorRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        **NOT_ADMIN,
        404: {"description": "No Arena Challenge has this id, or no signed-up user has this username or email."},
        409: {"description": "The user is an Arena Evaluator here already, or the Arena Challenge is Closed."},
        422: {"description": "The username or email is missing or empty."},
    },
)
def add_evaluator(
    body: EvaluatorAdd,
    db: db_dependency,
    admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
):
    """Add a signed-up user, by username or email, as an Arena Evaluator.
    They must have signed in once, so the Arena knows them."""
    try:
        evaluator = arena_evaluators.add(db, arena_challenge, body.user, admin, clock())
    except arena_evaluators.EvaluatorsOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_evaluators.UserNotFound:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"No user has the username or email {body.user}. They need to sign in once first.",
        ) from None
    except arena_evaluators.AlreadyEvaluator:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"{body.user} is already an Arena Evaluator here."
        ) from None
    return EvaluatorRead.from_evaluator(evaluator)


@router.delete(
    "/{user_id:path}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **NOT_ADMIN,
        404: {"description": "No Arena Challenge has this id, or the user is not one of its Arena Evaluators."},
        409: {"description": "The Arena Challenge is Closed."},
    },
)
def remove_evaluator(
    user_id: str, db: db_dependency, _admin: admin_dependency, arena_challenge: arena_challenge_dependency
):
    """Take the user off this Arena Challenge's Arena Evaluators. Their Votes
    and the Ratings they moved stay, and an Open Battle of theirs can still
    be voted on."""
    try:
        arena_evaluators.remove(db, arena_challenge, user_id)
    except arena_evaluators.EvaluatorsOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_evaluators.NotAnEvaluator:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="This user is not an Arena Evaluator of this Arena Challenge."
        ) from None
