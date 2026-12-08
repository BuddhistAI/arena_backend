"""The public Arena Leaderboard of an Arena Challenge.

Readable without signing in, for Live and Closed Arena Challenges alike.
"""

import uuid
from typing import Annotated, List

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from database import get_db
from schemas.arena_leaderboard import ArenaLeaderboardEntry
from service import arena_leaderboard

router = APIRouter(prefix="/arena/challenges", tags=["arena challenges"])


@router.get(
    "/{arena_challenge_id}/leaderboard",
    response_model=List[ArenaLeaderboardEntry],
    summary="Read an Arena Challenge's Arena Leaderboard",
    responses={404: {"description": "No Arena Challenge has this id."}},
)
def read_arena_leaderboard(
    db: Annotated[Session, Depends(get_db)],
    arena_challenge_id: uuid.UUID = Path(..., description="The Arena Challenge's id"),
):
    """Public. The Arena Models with at least one Vote in this Arena
    Challenge, disabled ones included, highest Rating first, each with its
    display name, Rating and Vote count."""
    try:
        return arena_leaderboard.leaderboard(db, arena_challenge_id)
    except arena_leaderboard.ArenaChallengeNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Arena Challenge not found") from None
