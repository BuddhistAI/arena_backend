"""``/arena/challenges``: the Zero-shot Arena's Arena Challenges.

The plural prefix never matches the template Arena's ``/arena/challenge``
routes, so both Arenas run side by side until launch.
"""

import uuid
from typing import Annotated, List

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from auth import require_admin
from database import get_db
from models.user import User
from models.zero_shot_arena_challenge import ZeroShotArenaChallenge
from ports.clock import Clock, get_clock
from ports.model_gateway import (
    COMPLETION_TIMEOUT_SECONDS,
    ModelGateway,
    ModelGatewayError,
    ModelGatewayTimeout,
    get_model_gateway,
)
from schemas.arena_challenges import (
    ArenaChallengeCreate,
    ArenaChallengeRead,
    ArenaChallengeRename,
    TryPrompt,
    TryPromptRead,
)
from service import arena_challenges

router = APIRouter(prefix="/arena/challenges", tags=["arena challenges"])

db_dependency = Annotated[Session, Depends(get_db)]
NOT_ADMIN = {403: {"description": "The signed-in user is not an admin."}}
NOT_FOUND = {404: {"description": "No Arena Challenge has this id."}}
ARENA_CHALLENGE_NOT_FOUND = "Arena Challenge not found"


def _arena_challenge_or_404(
    db: db_dependency,
    challenge_id: uuid.UUID = Path(..., description="The Arena Challenge's id"),
) -> ZeroShotArenaChallenge:
    challenge = arena_challenges.get(db, challenge_id)
    if challenge is None:
        raise HTTPException(status_code=404, detail=ARENA_CHALLENGE_NOT_FOUND)
    return challenge


@router.get("", response_model=List[ArenaChallengeRead], summary="List the Live and Closed Arena Challenges")
def list_arena_challenges(db: db_dependency):
    """Public: no sign-in needed. Newest first."""
    return arena_challenges.list_all(db)


@router.post(
    "",
    response_model=ArenaChallengeRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create an Arena Challenge, Live at once (admin)",
    responses=NOT_ADMIN,
)
def create_arena_challenge(
    fields: ArenaChallengeCreate,
    db: db_dependency,
    admin: User = Depends(require_admin),
    clock: Clock = Depends(get_clock),
):
    """The languages and the Arena Prompt can never be changed afterwards."""
    return arena_challenges.create(db, fields, admin, clock())


@router.post(
    "/try-prompt",
    response_model=TryPromptRead,
    summary="Run a draft Arena Prompt on one Arena Model with sample text (admin)",
    responses={
        **NOT_ADMIN,
        502: {"description": "The model call failed."},
        503: {"description": "OPENROUTER_API_KEY is not set."},
        504: {"description": "The model did not answer in time."},
    },
)
def try_arena_prompt(
    attempt: TryPrompt,
    admin: User = Depends(require_admin),
    gateway: ModelGateway = Depends(get_model_gateway),
):
    """The model's output and usage (tokens and cost). Nothing is stored, it
    counts toward no limit and no Rating moves."""
    try:
        completion = arena_challenges.try_prompt(gateway, attempt.model_id, attempt.prompt, attempt.text)
    except ModelGatewayTimeout:
        raise HTTPException(
            status_code=504, detail=f"The model did not answer within {COMPLETION_TIMEOUT_SECONDS} seconds."
        ) from None
    except ModelGatewayError as exc:
        raise HTTPException(status_code=502, detail=f"The model call failed: {exc}") from None
    return TryPromptRead.from_completion(completion)


@router.patch(
    "/{challenge_id}",
    response_model=ArenaChallengeRead,
    summary="Rename an Arena Challenge (admin)",
    responses={**NOT_ADMIN, **NOT_FOUND, 422: {"description": "A field other than the name was sent."}},
)
def rename_arena_challenge(
    change: ArenaChallengeRename,
    db: db_dependency,
    admin: User = Depends(require_admin),
    challenge: ZeroShotArenaChallenge = Depends(_arena_challenge_or_404),
):
    """Only the name changes. The Arena Prompt, the languages and the status
    are refused (ADR 0002); Close has its own route."""
    return arena_challenges.rename(db, challenge, change.name)


@router.post(
    "/{challenge_id}/close",
    response_model=ArenaChallengeRead,
    summary="Close an Arena Challenge for good (admin)",
    responses={**NOT_ADMIN, **NOT_FOUND, 409: {"description": "It is Closed already."}},
)
def close_arena_challenge(
    db: db_dependency,
    admin: User = Depends(require_admin),
    challenge: ZeroShotArenaChallenge = Depends(_arena_challenge_or_404),
    clock: Clock = Depends(get_clock),
):
    """A Closed Arena Challenge accepts no new Battles and keeps its Arena
    Leaderboard. Closing is final: there is no way to reopen it."""
    try:
        return arena_challenges.close(db, challenge, clock())
    except arena_challenges.AlreadyClosed:
        raise HTTPException(status_code=409, detail="This Arena Challenge is Closed already.")


@router.delete(
    "/{challenge_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an Arena Challenge that has no Battles (admin)",
    responses={**NOT_ADMIN, **NOT_FOUND, 409: {"description": "It has Battles; Close it instead."}},
)
def delete_arena_challenge(
    db: db_dependency,
    admin: User = Depends(require_admin),
    challenge: ZeroShotArenaChallenge = Depends(_arena_challenge_or_404),
):
    """Only while it has no Battles, so Votes and Ratings never vanish."""
    try:
        arena_challenges.delete(db, challenge)
    except arena_challenges.HasBattles:
        raise HTTPException(
            status_code=409,
            detail="This Arena Challenge has Battles and cannot be deleted. Close it instead.",
        )
