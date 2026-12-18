"""Reviewer photo: a photo an evaluation manager uploaded for a user who
reviews evaluations (see ``service.reviewer_photos``).

Kept apart from ``user``, whose ``picture`` comes from Auth0 and is never shown
as a reviewer photo. One photo per user, shown in every evaluation they review.
"""

from sqlalchemy import Column, DateTime, ForeignKey, String

from database import Base


class ReviewerPhoto(Base):
    __tablename__ = "reviewer_photo"

    user_id = Column(
        String, ForeignKey("user.id", name="fk_reviewer_photo_user", ondelete="CASCADE"), primary_key=True
    )
    # Object storage key under the public prefix; the URL is derived from it.
    object_key = Column(String, nullable=False)
    # Who uploaded it: they may replace or remove it, as may admins.
    set_by = Column(String, ForeignKey("user.id", name="fk_reviewer_photo_set_by", ondelete="SET NULL"), nullable=True)
    # Naive UTC from the clock port.
    updated_at = Column(DateTime, nullable=False)
