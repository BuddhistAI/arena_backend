"""``/arena/challenges``: the Zero-shot Arena's Arena Challenges."""

from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from auth import get_optional_user
from database import get_db
from models.user import User
from schemas.arena_challenges import ArenaChallengeRead
from service import arena_challenges, arena_evaluators, arena_questions, platform_access

router = APIRouter(prefix="/arena/challenges", tags=["arena challenges"])

db_dependency = Annotated[Session, Depends(get_db)]


@router.get("", response_model=List[ArenaChallengeRead], summary="List the Live and Closed Arena Challenges")
def list_arena_challenges(db: db_dependency, user: Optional[User] = Depends(get_optional_user)):
    """Public: no sign-in needed. Newest first. Every Arena Challenge is
    listed, so its Arena Leaderboard stays public; ``can_battle`` says
    whether the user asking may start Battles in it (false in an
    ``evaluators`` one unless they are one of its Arena Evaluators or an
    admin)."""
    evaluator_of = arena_evaluators.evaluating(db, user)
    done = arena_questions.done_by(db, user)
    result = []
    for arena_challenge in arena_challenges.list_all(db):
        evaluation = platform_access.for_arena(db, arena_challenge.id)
        if evaluation is not None and not platform_access.visible(db, evaluation, user):
            continue
        changes = {
            "can_battle": arena_evaluators.may_battle_in(arena_challenge, user, evaluator_of),
            "questions_done": done.get(arena_challenge.id, 0),
        }
        if evaluation is not None:
            changes["can_battle"] = "human" in evaluation.methods and platform_access.participates(db, evaluation, user)
            if not platform_access.results_visible(db, evaluation, user):
                changes["battle_count"] = 0
            if not platform_access.materials_visible(db, evaluation, user):
                changes.update(prompt="", skill=None)
        result.append(ArenaChallengeRead.model_validate(arena_challenge).model_copy(update=changes))
    return result
