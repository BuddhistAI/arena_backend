"""User photos: one uploaded picture per user, set by the user on their
Profile or by an evaluation manager for one of its reviewers. It is shown on
the Profile, in the sidebar and wherever they are listed as a reviewer. The
Auth0 ``User.picture`` is never used for this.

Who may change it, since one photo is shown everywhere:

- The person themselves, always, even a photo a manager uploaded for them.
- Anyone who manages an evaluation they review (its owner or an admin) may
  add a photo for them when they have none.
- Whoever set the current photo may replace or remove it, so a photo the
  person set themselves is theirs alone (and admins').
- Admins may replace or remove any photo.

Every upload is decoded, cropped to a square and re-encoded as a 256x256
WebP, which also drops EXIF metadata such as GPS location. Photos are stored
under the public prefix with a random key, and the old object is deleted when
a photo is replaced or removed.
"""

import datetime
import io
import uuid
from typing import Dict, List, Optional

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from models.platform import EvaluationMember
from models.reviewer_photo import ReviewerPhoto
from models.user import ADMIN_ROLE, User
from ports.object_storage import ObjectStorage, public_key

MAX_PHOTO_BYTES = 5 * 1024 * 1024
# Refuse decompression bombs before decoding: a 5 MB file can still claim
# billions of pixels.
MAX_PHOTO_PIXELS = 40_000_000
PHOTO_SIZE = 256
ACCEPTED_FORMATS = {"JPEG", "PNG", "WEBP"}


def may_change(user_id: str, photo: Optional[ReviewerPhoto], actor: User) -> bool:
    """Whether ``actor`` may set or remove ``user_id``'s photo, given that
    ``actor`` is that user or manages an evaluation they review."""
    return (
        actor.role == ADMIN_ROLE or actor.id == user_id or photo is None or photo.set_by == actor.id
    )


def photo_url(db, user_id: str, storage: ObjectStorage) -> Optional[str]:
    photo = db.get(ReviewerPhoto, user_id)
    return storage.public_url(photo.object_key) if photo else None


def with_photos(db, items: List[Dict], storage: ObjectStorage, actor: User) -> List[Dict]:
    """Add ``photo_url`` (or None) and ``can_change_photo`` to each member
    row of ``platform_evaluations.members``."""
    ids = [item["user_id"] for item in items]
    photos = {p.user_id: p for p in db.query(ReviewerPhoto).filter(ReviewerPhoto.user_id.in_(ids))} if ids else {}
    for item in items:
        photo = photos.get(item["user_id"])
        item["photo_url"] = storage.public_url(photo.object_key) if photo else None
        item["can_change_photo"] = may_change(item["user_id"], photo, actor)
    return items


def normalize(content: bytes) -> bytes:
    """The upload as a square ``PHOTO_SIZE`` WebP, or a 422."""
    if not content:
        raise HTTPException(422, "Choose an image file.")
    if len(content) > MAX_PHOTO_BYTES:
        raise HTTPException(422, "Use an image of at most 5 MB.")
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.format not in ACCEPTED_FORMATS:
                raise HTTPException(422, "Use a JPEG, PNG or WebP image.")
            width, height = image.size
            if width * height > MAX_PHOTO_PIXELS:
                raise HTTPException(422, "This image is too large. Use one under 40 megapixels.")
            image.load()
            # Phones store rotation in EXIF; apply it before EXIF is dropped.
            image = ImageOps.exif_transpose(image)
            image = image.convert("RGBA" if image.mode in ("RGBA", "LA", "P") else "RGB")
            square = ImageOps.fit(image, (PHOTO_SIZE, PHOTO_SIZE), method=Image.Resampling.LANCZOS)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, "This file could not be read as an image. Use a JPEG, PNG or WebP image.") from None
    out = io.BytesIO()
    square.save(out, format="WEBP", quality=85, method=6)
    return out.getvalue()


def _current(db, user_id: str, actor: User) -> Optional[ReviewerPhoto]:
    """The user's photo, if any, once ``actor`` may change it."""
    photo = db.get(ReviewerPhoto, user_id)
    if not may_change(user_id, photo, actor):
        raise HTTPException(403, "Someone else set this photo. Ask them, the person or an administrator to change it.")
    return photo


def _reviewer(db, evaluation, user_id: str) -> None:
    if db.get(EvaluationMember, (evaluation.id, user_id)) is None:
        raise HTTPException(404, "Team member not found.")


def set_photo(db, evaluation, user_id: str, content: bytes, actor: User, storage: ObjectStorage,
              now: datetime.datetime) -> str:
    """Store ``content`` as the photo of a reviewer of ``evaluation``."""
    _reviewer(db, evaluation, user_id)
    return store(db, user_id, content, actor, storage, now)


def remove_photo(db, evaluation, user_id: str, actor: User, storage: ObjectStorage) -> None:
    _reviewer(db, evaluation, user_id)
    delete(db, user_id, actor, storage)


def store(db, user_id: str, content: bytes, actor: User, storage: ObjectStorage, now: datetime.datetime) -> str:
    """Store ``content`` as ``user_id``'s photo, replacing any old one.
    Returns the new photo's public URL."""
    photo = _current(db, user_id, actor)
    image = normalize(content)
    key = public_key("reviewer-photos", f"{uuid.uuid4()}.webp")
    storage.put(key, image, content_type="image/webp")
    old_key = photo.object_key if photo else None
    try:
        if photo is None:
            photo = ReviewerPhoto(user_id=user_id)
            db.add(photo)
        photo.object_key, photo.set_by, photo.updated_at = key, actor.id, now
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(key)
        raise
    if old_key:
        storage.delete(old_key)
    return storage.public_url(key)


def delete(db, user_id: str, actor: User, storage: ObjectStorage) -> None:
    photo = _current(db, user_id, actor)
    if photo is None:
        raise HTTPException(404, "There is no photo to remove.")
    key = photo.object_key
    db.delete(photo)
    db.commit()
    storage.delete(key)
