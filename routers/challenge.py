from fastapi import APIRouter, status, HTTPException, Depends, Path
from fastapi.responses import RedirectResponse
from typing import Annotated, List, Optional
from sqlalchemy.orm import Session
from models import Challenge
from models.user import User
from database import get_db
from schemas.challenge import ChallengeAdminRead, ChallengeRead, ChallengeWithCategoryRead
from uuid import UUID
from sqlalchemy.orm import joinedload
from auth import require_admin, get_optional_user
from service import platform_access
import re
import unicodedata
import uuid
from ports.object_storage import ObjectStorage, get_object_storage
from service.challenge_download import NoDataset, presigned_dataset_url

# Constants
CHALLENGE_NOT_FOUND_MESSAGE = "Challenge not found"
# GitHub allows 100 characters in a repo name; leave room for "challenge-".
REPO_SLUG_MAX_LENGTH = 89

router = APIRouter(prefix="/challenges", tags=["challenges"])

db_dependency = Annotated[Session, Depends(get_db)]


def _live_challenges(db: Session):
    """Challenges that are not deleted: a deleted Challenge is a tombstone the
    arena no longer shows (see ``Challenge.deleted_at``)."""
    return db.query(Challenge).filter(Challenge.deleted_at.is_(None))


def _live_challenge_or_404(db: Session, challenge_id: UUID) -> Challenge:
    challenge = _live_challenges(db).filter(Challenge.id == challenge_id).one_or_none()
    if challenge is None:
        raise HTTPException(status_code=404, detail=CHALLENGE_NOT_FOUND_MESSAGE)
    return challenge


def _challenge_or_404(db: Session, challenge_id: UUID) -> Challenge:
    """Any Challenge, deleted ones included: for admin reads and Resync."""
    challenge = db.get(Challenge, challenge_id)
    if challenge is None:
        raise HTTPException(status_code=404, detail=CHALLENGE_NOT_FOUND_MESSAGE)
    return challenge


def _with_evaluation(challenge: Challenge, evaluation) -> Challenge:
    challenge.evaluation_id = evaluation.id if evaluation else None
    return challenge


# for listing all challenges

@router.get("/list", response_model=List[ChallengeWithCategoryRead])
async def list_challenges_with_category(db: db_dependency, user: Optional[User] = Depends(get_optional_user)):
    try:
        # Eager load the category relationship
        challenges = _live_challenges(db).options(joinedload(Challenge.category)).all()
        return [_with_evaluation(challenge, evaluation) for challenge in challenges
                if (evaluation := platform_access.for_benchmark(db, challenge.id)) is None or platform_access.visible(db, evaluation, user)]
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# for admins: every Challenge, deleted ones included, with its sync state

@router.get(
    "/admin/list",
    response_model=List[ChallengeAdminRead],
    summary="List every challenge, deleted ones included (admin)",
    responses={403: {"description": "The signed-in user is not an admin."}},
)
def admin_list_challenges(db: db_dependency, current_user: User = Depends(require_admin)):
    """Every Challenge with its storage keys, sync status and last sync error,
    including deleted ones (whose repo archiving may have failed)."""
    return (
        db.query(Challenge)
        .options(joinedload(Challenge.category))
        .order_by(Challenge.created_at)
        .all()
    )


@router.get(
    "/admin/{challenge_id}",
    response_model=ChallengeAdminRead,
    summary="Read a challenge, even a deleted one (admin)",
    responses={403: {"description": "The signed-in user is not an admin."}},
)
def admin_get_challenge(
    db: db_dependency,
    current_user: User = Depends(require_admin),
    challenge_id: UUID = Path(..., description="This is the ID of the challenge"),
):
    return _challenge_or_404(db, challenge_id)


# for getting a specific challenge

@router.get("/{challenge_id}", response_model=ChallengeRead)
async def get_challenge(db: db_dependency, challenge_id: UUID = Path(..., description="This is the ID of the challenge"), user: Optional[User] = Depends(get_optional_user)):
    evaluation = platform_access.for_benchmark(db, challenge_id)
    platform_access.guard(db, evaluation, user)
    return _with_evaluation(_live_challenge_or_404(db, challenge_id), evaluation)


@router.get(
    "/{challenge_id}/download/dataset",
    status_code=status.HTTP_307_TEMPORARY_REDIRECT,
    response_class=RedirectResponse,
    responses={404: {"description": "No live Challenge has that id, or its Dataset is not built yet."}},
)
def download_challenge_dataset(
    db: db_dependency,
    user: Optional[User] = Depends(get_optional_user),
    storage: ObjectStorage = Depends(get_object_storage),
    challenge_id: UUID = Path(..., description="This is the ID of the challenge"),
) -> RedirectResponse:
    """
    Download a Challenge's Dataset as ``<repo name>-dataset.zip``; no sign-in.
    It holds the Inputs, the sample Predictions File, a README and, when the
    Challenge has them, its media files: everything needed to run inference
    and submit. Never the Ground Truth. Redirects to a short-lived storage URL.
    """
    return RedirectResponse(_dataset_url(db, user, storage, challenge_id))


@router.get("/{challenge_id}/download/dataset/link")
def challenge_dataset_link(
    db: db_dependency,
    user: Optional[User] = Depends(get_optional_user),
    storage: ObjectStorage = Depends(get_object_storage),
    challenge_id: UUID = Path(..., description="This is the ID of the challenge"),
) -> dict:
    """The same storage URL as ``{"url"}``. A page asks for it with the
    person's sign-in, which a plain link to the redirect cannot carry."""
    return {"url": _dataset_url(db, user, storage, challenge_id)}


def _dataset_url(db: Session, user: Optional[User], storage: ObjectStorage, challenge_id: UUID) -> str:
    challenge = _live_challenge_or_404(db, challenge_id)
    platform_access.guard_benchmark(db, challenge_id, user, materials=True)
    try:
        return presigned_dataset_url(storage, challenge)
    except NoDataset:
        raise HTTPException(status_code=404, detail="This Challenge's Dataset is not built yet.")

# for creating a challenge

def repo_name_for(title: str, challenge_id: uuid.UUID) -> str:
    """``challenge-<slug-of-title>``: ASCII letters and digits, lowercased,
    other runs of characters collapsed to one hyphen. A title with no ASCII
    letter or digit (e.g. all Tibetan) gives ``challenge-<short id>``, the
    first 8 hex digits of the Challenge id."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")
    slug = slug[:REPO_SLUG_MAX_LENGTH].strip("-")
    return f"challenge-{slug or challenge_id.hex[:8]}"


# for resyncing a challenge

@router.post(
    "/resync/{challenge_id}",
    response_model=ChallengeAdminRead,
    status_code=status.HTTP_200_OK,
    summary="Resync a challenge's repo",
    responses={403: {"description": "The signed-in user is not an admin."}},
)
def resync_challenge(
    db: db_dependency,
    current_user: User = Depends(require_admin),
    challenge_id: UUID = Path(..., description="This is the ID of the challenge to resync"),
):
    """
    Resync a Challenge (admin only): reset its sync attempts and set its sync
    status to ``pending``. The Sync Worker then rebuilds the repo entirely from
    the arena's data, creating it if it is missing and replacing every file,
    so edits made directly on GitHub are overwritten. Typically used after a
    sync ``failed`` once its cause (``last_sync_error``) is fixed. On a
    deleted Challenge it retries archiving the repo instead.
    """
    challenge = _challenge_or_404(db, challenge_id)
    if platform_access.for_benchmark(db, challenge_id) is not None:
        raise HTTPException(409, "Studio benchmark files stay behind evaluation access controls and are not published to a public repository.")
    challenge.queue_sync()
    db.commit()
    db.refresh(challenge)
    return challenge
