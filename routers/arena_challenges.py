"""``/arena/challenges``: the Zero-shot Arena's Arena Challenges.

The plural prefix never matches the template Arena's ``/arena/challenge``
routes, so both Arenas run side by side until launch.
"""

from typing import Annotated, List

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from auth import require_admin
from database import get_db
from models.user import User
from ports.clock import Clock, get_clock
from schemas.arena_challenges import ArenaChallengeCreate, ArenaChallengeRead
from service import arena_challenges

router = APIRouter(prefix="/arena/challenges", tags=["arena challenges"])

db_dependency = Annotated[Session, Depends(get_db)]
NOT_ADMIN = {403: {"description": "The signed-in user is not an admin."}}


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
