from sqlalchemy import Column, String, DateTime, Float, ForeignKey, Enum, JSON, CheckConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Query, Session, relationship
from sqlalchemy.sql.elements import ColumnElement
from database import Base
from models.challenge import SyncStatus
from models.columns import EnumString, one_of
from service import scorer_catalogue
import datetime
import uuid
import enum
from typing import Any, Dict, List, Optional

class SubmissionStatus(enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class SubmissionType(str, enum.Enum):
    """What a Submission's Artifact is (see GLOSSARY.md)."""

    MODEL = "model"
    PROMPT = "prompt"
    SKILL = "skill"


class Submission(Base):
    """One entry on a Challenge: a Predictions File scored by the Challenge's
    Scorer, with the Artifact that produced it (see GLOSSARY.md)."""
    __tablename__ = "submission"
    __table_args__ = (
        CheckConstraint(one_of("type", SubmissionType), name="ck_submission_type"),
        CheckConstraint(one_of("sync_status", SyncStatus), name="ck_submission_sync_status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, unique=True, nullable=False)
    user_id = Column(String, ForeignKey("user.id"), nullable=False, index=True)
    challenge_id = Column(UUID(as_uuid=True), ForeignKey("challenge.id"), nullable=False, index=True)
    type = Column(EnumString(SubmissionType), nullable=False)
    name = Column(String, nullable=False)
    description = Column(String, nullable=True)
    # Set only for Model Submissions: the model name, shared across Challenges.
    model_id = Column(UUID(as_uuid=True), ForeignKey("model.id"), nullable=True, index=True)
    model_link = Column(String, nullable=True)
    # Prompt and Skill only. A free-text model id, deliberately not a reference
    # to a model: it may name a model the arena has never seen.
    execution_model = Column(String, nullable=True)
    recommended_model = Column(String, nullable=True)
    preferred_model = Column(String, nullable=True)
    license = Column(String, nullable=True)
    # Private object storage key of the prompt (markdown) or skill zip.
    artifact_url = Column(String, nullable=True)
    # Private object storage key; Predictions are never published.
    predictions_url = Column(String, nullable=False)
    status = Column(Enum(SubmissionStatus), nullable=False, default=SubmissionStatus.PENDING)
    status_message = Column(String, nullable=True)  # For error messages or progress info
    # Unrounded, so ranking ties are broken by the real value.
    headline_metric = Column(Float, nullable=True)
    score_details = Column(JSON, nullable=True)
    # Actual successful scoring time. Historical rows remain unknown; neither
    # submission nor synchronization timestamps establish when scoring finished.
    scored_at = Column(DateTime, nullable=True)
    # Challenge Repo: the Submission's folder, set once it is published.
    # Its sync rides on the Challenge's (see ``sync_worker``).
    repo_path = Column(String, nullable=True)
    # The public username its ``submission.json`` was first published under.
    # Later syncs keep it, so a rename does not rewrite what is published.
    published_submitter = Column(String, nullable=True)
    sync_status = Column(
        String, nullable=False, default=SyncStatus.PENDING.value, server_default=SyncStatus.PENDING.value
    )
    # Set when the submitter or an admin deletes it. The row stays so the
    # daily limit still counts it; a deleted Submission is gone from the API.
    deleted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    updated_at = Column(DateTime, nullable=False, default=lambda: datetime.datetime.now(datetime.timezone.utc), onupdate=lambda: datetime.datetime.now(datetime.timezone.utc))

    challenge = relationship("Challenge")

    @property
    def public_summary(self) -> Optional[List[Dict[str, Any]]]:
        """The Scorer's Public Summary of the score, the only part of
        ``score_details`` that leaves the arena; None until scored."""
        if self.score_details is None:
            return None
        return scorer_catalogue.summarise(self.challenge.scorer_name, self.score_details)

    @hybrid_property
    def is_live(self) -> bool:
        """Not deleted; usable in queries as ``filter(Submission.is_live)``."""
        return self.deleted_at is None

    @is_live.expression
    def is_live(cls) -> ColumnElement[bool]:
        return cls.deleted_at.is_(None)

    @classmethod
    def live(cls, db: Session) -> "Query[Submission]":
        """The Submissions that were not deleted, the only ones the API shows.

        Args:
            db: Database session.

        Returns:
            A query of the live Submissions, to filter further.
        """
        return db.query(cls).filter(cls.is_live)

    def mark_synced(self, repo_path: str, *, submitter: str) -> None:
        """The Submission's folder is in the Challenge Repo at ``repo_path``,
        published under the public username ``submitter``.

        Args:
            repo_path: The folder's path in the Challenge Repo.
            submitter: The username its ``submission.json`` holds.
        """
        self.sync_status = SyncStatus.SYNCED
        self.repo_path = repo_path
        self.published_submitter = submitter

    def submitter_to_publish(self, current_username: str) -> str:
        """The public username to publish the Submission under: the one it was
        first published under, so a rename does not rewrite what is published,
        or else its submitter's current one.

        Args:
            current_username: The submitter's public username now.

        Returns:
            The username its ``submission.json`` holds.
        """
        return self.published_submitter or current_username

    def queue_sync(self) -> None:
        """Wait for the next sync of the Challenge to publish the folder."""
        self.sync_status = SyncStatus.PENDING

    def record_failed_sync(self) -> None:
        """Its folder could not be published: its Challenge's sync ran out of
        attempts, or its Artifact is missing from storage."""
        self.sync_status = SyncStatus.FAILED
