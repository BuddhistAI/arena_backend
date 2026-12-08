"""Admin Battle oversight: the Battles of one Arena Challenge.

Battles are private to their starter and admins, so this admin list is the
only way to list them; there is no public way to browse Battles. A single
Battle is read at ``GET /arena/battles/{id}``, where admins always see its
models.
"""

import uuid
from typing import Annotated, List

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from database import get_db
from models.user import User
from routers.arena_models import require_signed_in_admin
from schemas.battles import BattleAdminRead, battle_read
from service import battles

router = APIRouter(prefix="/arena/challenges", tags=["arena battles"])


@router.get(
    "/{arena_challenge_id}/battles",
    response_model=List[BattleAdminRead],
    summary="List an Arena Challenge's Battles (admin)",
    responses={
        401: {"description": "Not signed in."},
        403: {"description": "Not an admin."},
        404: {"description": "No Arena Challenge has this id."},
    },
)
def list_arena_challenge_battles(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_signed_in_admin)],
    arena_challenge_id: uuid.UUID = Path(..., description="The Arena Challenge's id"),
):
    """Every Battle of the Arena Challenge, newest first, by any user and in
    any status: input, both outputs, both Arena Models, status, result,
    error and each side's usage (tokens, cost, served model, provider)."""
    try:
        found = battles.list_for_arena_challenge(db, arena_challenge_id)
    except battles.ArenaChallengeNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Arena Challenge not found") from None
    return [battle_read(battle, admin) for battle in found]
