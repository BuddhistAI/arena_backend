"""Arena Evaluator: a user an admin added to one Arena Challenge, so they may
start Battles there while its access is ``evaluators`` (see
``ArenaChallengeAccess``).

The list is kept whatever the access, so switching an Arena Challenge back
and forth between ``open`` and ``evaluators`` never loses it. Removing an
evaluator deletes the row; their Battles, Votes and the Ratings they moved
stay.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Index, PrimaryKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID

from database import Base


class ArenaChallengeEvaluator(Base):
    __tablename__ = "arena_challenge_evaluator"
    __table_args__ = (
        PrimaryKeyConstraint("arena_challenge_id", "user_id", name="pk_arena_challenge_evaluator"),
        # Listing the Arena Challenges a user may battle in looks them up by user.
        Index("ix_arena_challenge_evaluator_user_id", "user_id"),
    )

    # Cascades, so deleting an Arena Challenge without Battles takes its
    # evaluators with it.
    arena_challenge_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "arena_challenge.id", name="fk_arena_challenge_evaluator_arena_challenge", ondelete="CASCADE"
        ),
        nullable=False,
    )
    user_id = Column(String, ForeignKey("user.id", name="fk_arena_challenge_evaluator_user"), nullable=False)
    added_by = Column(String, ForeignKey("user.id", name="fk_arena_challenge_evaluator_added_by"), nullable=False)
    # Naive UTC from the clock port.
    added_at = Column(DateTime, nullable=False)
