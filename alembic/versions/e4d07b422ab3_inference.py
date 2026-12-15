"""Independent funding tables. No legacy allocations inferred."""
from sqlalchemy import Column, String, ForeignKey, DateTime, Integer, JSON, Numeric, Boolean
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import declarative_base
from alembic import op
from sqlalchemy import Table, inspect

revision = "e4d07b422ab3"
down_revision = "eb02dceb3821"

Base = declarative_base()
for table, kind in (("user", String), ("battle", UUID), ("platform_evaluation", UUID), ("platform_ai_run", UUID), ("submission", UUID)):
    Table(table, Base.metadata, Column("id", kind, primary_key=True))


class Policy(Base):
    __tablename__ = "inference_policy"
    id = Column(Integer, primary_key=True)
    limits = Column(JSON, nullable=False)


class Account(Base):
    __tablename__ = "inference_account"
    user_id = Column(String, ForeignKey("user.id"), primary_key=True)
    allowance = Column(Integer, nullable=False)
    requested = Column(Boolean, nullable=False, default=False)
    favorites = Column(JSON, nullable=False, default=list)


class Credential(Base):
    __tablename__ = "inference_key"
    scope = Column(String, primary_key=True)
    version = Column(String, nullable=False)
    ciphertext = Column(String)
    suffix = Column(String)


class Allocation(Base):
    __tablename__ = "inference_allocation"
    evaluation_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id"), primary_key=True)
    source = Column(String, nullable=False, default="credits")
    budget = Column(Numeric, nullable=False, default=0)
    sponsor_budget = Column(Numeric, nullable=False, default=0)
    sponsored = Column(Integer, nullable=False, default=0)


class Charge(Base):
    __tablename__ = "inference_charge"
    battle_id = Column(UUID(as_uuid=True), ForeignKey("battle.id"), primary_key=True)
    evaluation_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id"), nullable=False, index=True)
    owner_id = Column(String, ForeignKey("user.id"), nullable=False, index=True)
    source = Column(String, nullable=False)
    scope = Column(String, ForeignKey("inference_key.scope"), nullable=False)
    version = Column(String, nullable=False)
    started = Column(DateTime, nullable=False, index=True)
    state = Column(String, nullable=False)
    reserved = Column(Numeric, nullable=False)
    amount = Column(Numeric, nullable=False)
    caps = Column(JSON, nullable=False)


class RunFunding(Base):
    __tablename__ = "inference_run_funding"
    run_id = Column(UUID(as_uuid=True), ForeignKey("platform_ai_run.id"), primary_key=True)
    owner_id = Column(String, ForeignKey("user.id"), nullable=False, index=True)
    source = Column(String, nullable=False)
    scope = Column(String, ForeignKey("inference_key.scope"), nullable=False)
    version = Column(String, nullable=False)


class TeamBudget(Base):
    __tablename__ = "inference_team"
    name = Column(String, primary_key=True)
    members = Column(JSON, nullable=False)
    credits = Column(Integer, nullable=False)
    usd = Column(Numeric, nullable=False)


class PredictionJob(Base):
    __tablename__ = "inference_predictions"
    id = Column(UUID(as_uuid=True), primary_key=True)
    evaluation_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id"), nullable=False, index=True)
    created_by = Column(String, ForeignKey("user.id"), nullable=False)
    created_at = Column(DateTime, nullable=False)
    updated = Column(DateTime, nullable=False)
    settings = Column(JSON, nullable=False)
    source = Column(String, nullable=False)
    scope = Column(String, ForeignKey("inference_key.scope"), nullable=False)
    version = Column(String, nullable=False)
    state = Column(String, nullable=False)
    budget_usd = Column(Numeric, nullable=False)
    amount = Column(Numeric, nullable=False)
    spent = Column(Numeric, nullable=False, default=0)
    usage = Column(JSON, nullable=False, default=list)
    submission_id = Column(UUID(as_uuid=True), ForeignKey("submission.id"))


def upgrade():
    for name in ("execution_model", "recommended_model"):
        if op.get_context().as_sql or name not in {c["name"] for c in inspect(op.get_bind()).get_columns("submission")}:
            op.add_column("submission", Column(name, String))
    for model in (Policy, Account, Credential, Allocation, Charge, RunFunding, PredictionJob, TeamBudget):
        if op.get_context().as_sql or not inspect(op.get_bind()).has_table(model.__tablename__):
            model.__table__.create(op.get_bind(), checkfirst=False)


def downgrade():
    tables = (TeamBudget, PredictionJob, RunFunding, Charge, Allocation, Credential, Account, Policy)
    if not op.get_context().as_sql:
        from sqlalchemy import text
        for model in tables:
            if op.get_bind().execute(text(f"SELECT 1 FROM {model.__tablename__} LIMIT 1")).first():
                raise RuntimeError("Retain populated funding tables. Roll back the application only.")
        if op.get_bind().execute(text("SELECT 1 FROM submission WHERE execution_model IS NOT NULL OR recommended_model IS NOT NULL LIMIT 1")).first():
            raise RuntimeError("Retain recorded execution models. Roll back the application only.")
    for model in tables:
        op.drop_table(model.__tablename__)
    op.drop_column("submission", "recommended_model")
    op.drop_column("submission", "execution_model")
