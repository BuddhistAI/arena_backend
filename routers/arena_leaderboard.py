"""The public Arena Leaderboard of an Arena Challenge.

Readable without signing in, for Live and Closed Arena Challenges alike.
"""

import uuid
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from database import get_db
from schemas.arena_leaderboard import ArenaLeaderboardEntry
from service import arena_leaderboard
from service import platform_access
from auth import get_optional_user
from models.user import User

router = APIRouter(prefix="/arena/challenges", tags=["arena challenges"])


@router.get(
    "/{arena_challenge_id}/leaderboard",
    response_model=List[ArenaLeaderboardEntry],
    response_model_exclude_none=True,
    summary="Read an Arena Challenge's Arena Leaderboard",
    responses={404: {"description": "No Arena Challenge has this id."}},
)
def read_arena_leaderboard(
    db: Annotated[Session, Depends(get_db)],
    arena_challenge_id: uuid.UUID = Path(..., description="The Arena Challenge's id"),
    user: Optional[User] = Depends(get_optional_user),
):
    """Public. The Arena Models with at least one Vote in this Arena
    Challenge, disabled ones included, highest Rating first, each with its
    display name, Rating and Vote count."""
    platform_access.guard_arena(db, arena_challenge_id, user, results=True)
    return arena_leaderboard.leaderboard(db, arena_challenge_id)
