"""The nullable audit column preserves existing battles and old study exports."""
import uuid
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from arena_setup import arena_challenge  # noqa: F401
from test_battle_start import start_battle
from test_platform import provider, draft, publish, cases

ROOT = Path(__file__).resolve().parents[1]


def test_human_audit_migration_preserves_existing_battle_and_adopts_create_all(app, client, arena_challenge, user_headers, db):
    from alembic import command
    from alembic.config import Config
    import database
    response = start_battle(client, user_headers, arena_challenge["id"])
    identifier = response.json()["id"]
    # Release the fixture's user refresh transaction before Alembic drops
    # the package-owner FK on its own PostgreSQL connection.
    db.rollback()
    config = Config(str(ROOT / "alembic.ini"))
    command.stamp(config, "head")
    try:
        command.downgrade(config, "a7f1b3c5d9e2")
        assert "generation_settings" not in {column["name"] for column in inspect(database.engine).get_columns("battle")}
        with database.engine.connect() as connection:
            assert connection.execute(text("SELECT COUNT(*) FROM battle WHERE id = :identifier"), {"identifier": uuid.UUID(identifier)}).scalar() == 1
        command.upgrade(config, "head")
        column = next(column for column in inspect(database.engine).get_columns("battle") if column["name"] == "generation_settings")
        assert column["nullable"]
        with database.engine.connect() as connection:
            assert connection.execute(text("SELECT generation_settings FROM battle WHERE id = :identifier"), {"identifier": uuid.UUID(identifier)}).scalar() is None
        # Adoption is idempotent where create_all made the column already.
        command.stamp(config, "a7f1b3c5d9e2")
        command.upgrade(config, "head")
    finally:
        command.upgrade(config, "head")


def test_prompt_study_export_does_not_require_new_battle_audit_column(client, user_headers, provider, db):
    import database
    from models import User
    from scripts.transfer_platform_study import export_study, import_study
    evaluation = publish(client, user_headers, draft(client, user_headers))
    cases(client, user_headers, evaluation)
    owner_id = user_headers["Authorization"].removeprefix("Bearer ")
    bundle = export_study(db, owner_id, [evaluation["id"]], include_runs=False)
    engine = create_engine("sqlite://")
    database.Base.metadata.create_all(engine)
    try:
        with sessionmaker(bind=engine)() as legacy_study:
            owner = db.get(User, owner_id)
            legacy_study.add(User(**{column.name: getattr(owner, column.name) for column in User.__table__.columns}))
            legacy_study.commit()
            import_study(legacy_study, owner_id, bundle)
            legacy_study.execute(text("ALTER TABLE battle DROP COLUMN generation_settings"))
            legacy_study.commit()
            assert export_study(legacy_study, owner_id, [evaluation["id"]], include_runs=False)["sha256"] == bundle["sha256"]
    finally:
        engine.dispose()
