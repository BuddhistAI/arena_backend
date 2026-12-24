import uuid
import datetime
from pydantic import BaseModel, Field, computed_field
from typing import Any, Dict, Optional
from models.challenge import Direction, SyncStatus
from ports.repo_host import challenge_repo_url
from service.challenge_download import dataset_download_path
from schemas.category import CategoryRead


class ChallengeRead(BaseModel):
    """Public view of a Challenge. Storage keys and the last sync error are
    internals and not part of it: participants download the Dataset from
    ``dataset_download_url``. Admins see the keys in ``ChallengeAdminRead``."""

    id: uuid.UUID
    title: str
    image_uri: Optional[str] = None
    category_id: uuid.UUID
    created_by: str  # Auth0 user ID
    description: Optional[str] = None
    status: Optional[str] = None

    scorer_name: str
    scorer_params: Dict[str, Any]
    direction: Direction
    scorer_label: str
    package_version: str

    repo_name: str
    sync_status: SyncStatus
    sync_attempts: int
    locked_at: Optional[datetime.datetime] = None

    @computed_field
    @property
    def locked(self) -> bool:
        """Locked once the first Submission arrived: the Scorer, its parameters
        and the data can no longer change."""
        return self.locked_at is not None

    # The platform test it scores, if any. Such a Challenge never gets a repo
    # on GitHub, whatever its ``sync_status`` says.
    evaluation_id: Optional[uuid.UUID] = None

    @computed_field
    @property
    def repo_url(self) -> str:
        """The Challenge Repo on GitHub. It exists once the Sync Worker has
        published the Challenge (``sync_status`` first becomes ``synced``)."""
        return challenge_repo_url(self.repo_name)

    # Read only to tell whether the Dataset is built; the key itself stays out
    # of the public view.
    dataset_key: Optional[str] = Field(default=None, exclude=True)

    @computed_field
    @property
    def dataset_download_url(self) -> Optional[str]:
        """Where the Dataset (Inputs, sample Predictions File, README and any
        media, in one zip) downloads from, relative to the API root; null until
        it is built for a Challenge created before Datasets existed."""
        if not self.dataset_key:
            return None
        return dataset_download_path(self.id)

    created_at: datetime.datetime
    updated_at: datetime.datetime

    class Config:
        from_attributes = True


class ChallengeWithCategoryRead(ChallengeRead):
    category: CategoryRead

    class Config:
        from_attributes = True


class ChallengeAdminRead(ChallengeWithCategoryRead):
    """Admin view of a Challenge, deleted ones included: the public view plus
    the storage keys, the last sync error and the deletion time."""

    inputs_key: str
    media_archive_key: Optional[str] = None
    ground_truth_key: str
    dataset_key: Optional[str] = None
    last_sync_error: Optional[str] = None
    deleted_at: Optional[datetime.datetime] = None
