"""A person's scholarly background, which they add on their profile.

Private unless they choose to share it (``public``): monastic status and
religious tradition are sensitive personal data. Votes stay anonymous either
way.
"""
from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String

from database import Base


class ScholarProfile(Base):
    __tablename__ = "user_scholar_profile"

    user_id = Column(String, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    # One of service.scholar.BACKGROUNDS, or None.
    background = Column(String(20), nullable=True)
    # As written: Geshe, Khenpo, Dr., …
    title = Column(String(40), nullable=True)
    # [{"language": one of LANGUAGES, "level": one of LEVELS}]
    languages = Column(JSON, nullable=False, default=list)
    # Context tag keys, the topics they feel able to judge.
    expertise = Column(JSON, nullable=False, default=list)
    public = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime, nullable=False)


class ScholarEducation(Base):
    """One school a person studied at, in the order they listed it."""
    __tablename__ = "user_scholar_education"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    position = Column(Integer, nullable=False)
    # One of service.scholar.INSTITUTIONS, or None.
    institution_type = Column(String(20), nullable=True)
    # As written: Drepung Gomang, Sarnath CIHTS, …
    name = Column(String(120), nullable=False)
    # One of service.scholar.TRADITIONS, or None.
    tradition = Column(String(20), nullable=True)
    # As written: Geshe Lharampa, PhD, …
    degree = Column(String(80), nullable=True)
