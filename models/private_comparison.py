"""Owner-only records, deliberately outside public evaluations and leaderboards."""
from sqlalchemy import Column, DateTime, ForeignKey, JSON, String
from database import Base


class PersonalAI(Base):
    __tablename__ = "platform_personal_ai"
    id = Column(String, primary_key=True)
    owner_id = Column(String, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String, nullable=False)
    base_model = Column(String, nullable=False)
    notes = Column(String, nullable=False)


class PrivateComparison(Base):
    __tablename__ = "platform_private_comparison"
    id = Column(String, primary_key=True)
    owner_id = Column(String, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False)
    # A frozen label survives profile edits. Never copy notes into a comparison.
    setup = Column(JSON, nullable=False)
    passages = Column(JSON, nullable=False)
