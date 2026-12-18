"""Reviewer photos: a picture an evaluation manager uploads for one of its
reviewers, shown wherever the reviewer is listed.

The photo belongs to the user, not to one evaluation, so it is uploaded once
and shown in every evaluation they review. The Auth0 ``User.picture`` is never
used for this.

Who may change it, since one photo is shown everywhere:

- Anyone who manages the evaluation (its owner or an admin) may add a photo
  for a reviewer of it who has none.
- Whoever set the current photo may replace or remove it.
- Admins may replace or remove any reviewer photo.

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


def may_change(photo: Optional[ReviewerPhoto], actor: User) -> bool:
    """Whether ``actor``, who manages an evaluation the photo's user reviews,
    may set or remove it."""
    return actor.role == ADMIN_ROLE or photo is None or photo.set_by == actor.id


def with_photos(db, items: List[Dict], storage: ObjectStorage, actor: User) -> List[Dict]:
    """Add ``photo_url`` (or None) and ``can_change_photo`` to each member
    row of ``platform_evaluations.members``."""
    ids = [item["user_id"] for item in items]
    photos = {p.user_id: p for p in db.query(ReviewerPhoto).filter(ReviewerPhoto.user_id.in_(ids))} if ids else {}
    for item in items:
        photo = photos.get(item["user_id"])
        item["photo_url"] = storage.public_url(photo.object_key) if photo else None
        item["can_change_photo"] = may_change(photo, actor)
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


def _current(db, evaluation, user_id: str, actor: User) -> Optional[ReviewerPhoto]:
    """The reviewer's photo, if any, once ``actor`` may change it."""
    if db.get(EvaluationMember, (evaluation.id, user_id)) is None:
        raise HTTPException(404, "Team member not found.")
    photo = db.get(ReviewerPhoto, user_id)
    if not may_change(photo, actor):
        raise HTTPException(403, "Another manager set this reviewer's photo. Ask them or an administrator to change it.")
    return photo


def set_photo(db, evaluation, user_id: str, content: bytes, actor: User, storage: ObjectStorage,
              now: datetime.datetime) -> str:
    """Store ``content`` as the reviewer's photo, replacing any old one.
    Returns the new photo's public URL."""
    photo = _current(db, evaluation, user_id, actor)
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


def remove_photo(db, evaluation, user_id: str, actor: User, storage: ObjectStorage) -> None:
    photo = _current(db, evaluation, user_id, actor)
    if photo is None:
        raise HTTPException(404, "This reviewer has no photo.")
    key = photo.object_key
    db.delete(photo)
    db.commit()
    storage.delete(key)
