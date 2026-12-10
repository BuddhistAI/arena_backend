"""Challenge data download: a short-lived storage URL for a Challenge's public
files, so a participant gets them from the arena without going to GitHub.

    path = download_path(challenge.id, ChallengeFile.MEDIA)   # for the API response
    url = presigned_download_url(storage, challenge, ChallengeFile.MEDIA)

Only public files are downloadable: the Inputs and the Media Archive. The
Ground Truth never is. The file is saved as ``<repo name>-inputs.jsonl`` or
``<repo name>-media.zip``, so downloads from different Challenges never clash.
"""

import enum
import uuid

from models.challenge import Challenge
from ports.object_storage import ObjectStorage

# Long enough to start a slow download; S3 checks the expiry only when the
# download starts, so a 2 GB archive still finishes after it.
DOWNLOAD_EXPIRY_SECONDS = 15 * 60


class ChallengeFile(str, enum.Enum):
    """A public file of a Challenge that participants download."""

    INPUTS = "inputs"
    MEDIA = "media"


# Each downloadable file: the Challenge column holding its storage key, and the
# suffix of the name it is saved under.
_FILES = {
    ChallengeFile.INPUTS: ("inputs_key", "-inputs.jsonl"),
    ChallengeFile.MEDIA: ("media_archive_key", "-media.zip"),
}


class ChallengeFileNotFound(Exception):
    """The Challenge has no such file (e.g. no Media Archive)."""


def download_path(challenge_id: uuid.UUID, file: ChallengeFile) -> str:
    """The API path the file downloads from, relative to the API root.

    Args:
        challenge_id: The Challenge.
        file: Which of its public files.

    Returns:
        The path; it redirects to a short-lived storage URL.
    """
    return f"/challenges/{challenge_id}/download/{file.value}"


def presigned_download_url(storage: ObjectStorage, challenge: Challenge, file: ChallengeFile) -> str:
    """A short-lived URL that downloads one of the Challenge's public files.

    Args:
        storage: Where the file is stored.
        challenge: A live Challenge.
        file: Which of its public files.

    Returns:
        The presigned URL, saved as ``<repo name>-inputs.jsonl`` or
        ``<repo name>-media.zip``.

    Raises:
        ChallengeFileNotFound: If the Challenge has no such file.
    """
    column, suffix = _FILES[file]
    key = getattr(challenge, column)
    if not key:
        raise ChallengeFileNotFound(file)
    return storage.presigned_download_url(
        key,
        expires_in_seconds=DOWNLOAD_EXPIRY_SECONDS,
        file_name=challenge.repo_name + suffix,
    )
