"""Media download: a short-lived storage URL for a Challenge's Media Archive,
so a participant gets the images or audio from the arena without going to
GitHub.

    path = media_download_path(challenge.id)   # for the API response
    url = presigned_media_url(storage, challenge)

The archive is saved as ``<repo name>-media.zip``, so downloads from different
Challenges never clash. The Ground Truth is never downloadable.
"""

import uuid

from models.challenge import Challenge
from ports.object_storage import ObjectStorage

# Long enough to start a slow download; S3 checks the expiry only when the
# download starts, so a 2 GB archive still finishes after it.
DOWNLOAD_EXPIRY_SECONDS = 15 * 60


class NoMediaArchive(Exception):
    """The Challenge has no Media Archive."""


def media_download_path(challenge_id: uuid.UUID) -> str:
    """The API path the Media Archive downloads from, relative to the API root.

    Args:
        challenge_id: The Challenge.

    Returns:
        The path; it redirects to a short-lived storage URL.
    """
    return f"/challenges/{challenge_id}/download/media"


def presigned_media_url(storage: ObjectStorage, challenge: Challenge) -> str:
    """A short-lived URL that downloads the Challenge's Media Archive.

    Args:
        storage: Where the archive is stored.
        challenge: A live Challenge.

    Returns:
        The presigned URL, saved as ``<repo name>-media.zip``.

    Raises:
        NoMediaArchive: If the Challenge has no Media Archive.
    """
    if not challenge.media_archive_key:
        raise NoMediaArchive(challenge.id)
    return storage.presigned_download_url(
        challenge.media_archive_key,
        expires_in_seconds=DOWNLOAD_EXPIRY_SECONDS,
        file_name=f"{challenge.repo_name}-media.zip",
    )
