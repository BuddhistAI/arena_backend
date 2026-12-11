"""Dataset download: a short-lived storage URL for a Challenge's Dataset
(``service.challenge_dataset``), so a participant gets everything needed to
run inference and submit from the arena, whatever the task, without going to
GitHub.

    path = dataset_download_path(challenge.id)   # for the API response
    url = presigned_dataset_url(storage, challenge)

The Dataset is saved as ``<repo name>-dataset.zip``, so downloads from
different Challenges never clash. The Ground Truth is never in it.
"""

import uuid

from models.challenge import Challenge
from ports.object_storage import ObjectStorage

# Long enough to start a slow download; S3 checks the expiry only when the
# download starts, so a 2 GB Dataset still finishes after it.
DOWNLOAD_EXPIRY_SECONDS = 15 * 60


class NoDataset(Exception):
    """The Challenge's Dataset is not built yet (created before Datasets existed)."""


def dataset_download_path(challenge_id: uuid.UUID) -> str:
    """The API path the Dataset downloads from, relative to the API root.

    Args:
        challenge_id: The Challenge.

    Returns:
        The path; it redirects to a short-lived storage URL.
    """
    return f"/challenges/{challenge_id}/download/dataset"


def presigned_dataset_url(storage: ObjectStorage, challenge: Challenge) -> str:
    """A short-lived URL that downloads the Challenge's Dataset.

    Args:
        storage: Where the Dataset is stored.
        challenge: A live Challenge.

    Returns:
        The presigned URL, saved as ``<repo name>-dataset.zip``.

    Raises:
        NoDataset: If the Challenge's Dataset is not built yet.
    """
    if not challenge.dataset_key:
        raise NoDataset(challenge.id)
    return storage.presigned_download_url(
        challenge.dataset_key,
        expires_in_seconds=DOWNLOAD_EXPIRY_SECONDS,
        file_name=f"{challenge.repo_name}-dataset.zip",
    )
