"""A participant retains its existing arena_model key across pools, battles and Elo."""

from sqlalchemy import Column, ForeignKey, String, JSON, Boolean, DateTime, Integer, false
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from database import Base


class SkillCollection(Base):
    """A named group of official skills, such as "Segmentation". Admins only
    create, rename and delete these; ``names`` maps a UI language code
    (``service.platform_terms.LANGUAGES``) to the name in that language."""
    __tablename__ = "skill_collection"
    id = Column(String, primary_key=True)
    names = Column(JSON, nullable=False)
    created_by = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class PackageVersion(Base):
    __tablename__ = "skill_package_version"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    owner_id = Column(String, ForeignKey("user.id"), nullable=False)
    shared = Column(Boolean, nullable=False)
    # Uploaded by an admin in Administration: listed first, as an official skill.
    # Admins may hide or show an official skill again; a user's share is final.
    official = Column(Boolean, nullable=False, default=False, server_default=false())
    # Official skills only, and only for finding them: a test never reads it.
    collection_id = Column(String, ForeignKey("skill_collection.id", ondelete="SET NULL"), nullable=True, index=True)
    collection = relationship("SkillCollection", lazy="joined")
    created_at = Column(DateTime, nullable=False)
    digest = Column(String, nullable=False)
    provenance = Column(JSON, nullable=False)
    manifest = Column(JSON, nullable=False)
    storage_key = Column(String, nullable=False)
    context_bytes = Column(Integer, nullable=False)


class Configuration(Base):
    __tablename__ = "arena_configuration"
    arena_id = Column(
        UUID(as_uuid=True),
        ForeignKey("arena_challenge.id", ondelete="CASCADE"),
        primary_key=True,
    )
    id = Column(String, ForeignKey("arena_model.id"), primary_key=True)
    model_id = Column(String, nullable=False)
    package_id = Column(String, ForeignKey("skill_package_version.id"))
    harness = Column(String, nullable=False)
    settings = Column(JSON)
