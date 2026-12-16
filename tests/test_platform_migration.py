"""New platform schema upgrade, explicit empty baseline and import ownership."""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[1]


def test_platform_migration_matches_models_and_keeps_existing_users(app):
    from alembic import command
    from alembic.config import Config
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    import database
    config = Config(str(ROOT / "alembic.ini"))
    command.stamp(config, "head")
    try:
        command.downgrade(config, "e3c7a9f1b5d2")
        assert not inspect(database.engine).has_table("platform_ai_answer")
        assert inspect(database.engine).has_table("user")
        assert inspect(database.engine).has_table("battle")
        command.upgrade(config, "head")
        with database.engine.connect() as connection:
            diffs = compare_metadata(MigrationContext.configure(connection), database.Base.metadata)
        assert not [diff for diff in diffs if "platform_" in repr(diff)]
        # Existing create_all installations can adopt this additive revision.
        command.stamp(config, "e3c7a9f1b5d2")
        command.upgrade(config, "head")
    finally:
        command.upgrade(config, "head")


def test_empty_baseline_records_head_and_refuses_existing_data(app):
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from scripts.bootstrap_database import bootstrap
    engine = create_engine("sqlite://")
    config = Config(str(ROOT / "alembic.ini"))
    bootstrap(engine, config)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == ScriptDirectory.from_config(config).get_current_head()
        assert connection.execute(text('SELECT COUNT(*) FROM "user"')).scalar() == 0
        assert connection.execute(text("SELECT COUNT(*) FROM platform_resource_suggestion WHERE status = 'accepted'")).scalar() == 28
    assert inspect(engine).has_table("platform_ai_answer")
    with pytest.raises(ValueError, match="not empty"):
        bootstrap(engine, config)


def test_study_import_requires_existing_owner_is_idempotent_and_preserves_private_provenance(db, make_user):
    import json
    from scripts.import_platform_evaluations import import_study
    from models.platform import Evaluation, DatasetVersion, CaseContribution
    manifest = {"study_id": "real-source-test", "evaluations": [{"name": "Knowledge", "task": "question_answer", "input_language": "en", "output_language": "en",
        "methods": ["ai"], "model_ids": ["provider/a", "provider/b"], "judge_model_ids": ["judge/c"], "prompt": "Answer carefully", "rubric": "Check fidelity", "reference_mode": "reference"}]}
    raw = (json.dumps({"id": "source-q1", "input": "Question?", "reference": "Human reference", "tags": ["Madhyamaka"],
        "metadata": {"source": {"document_id": "private-doc"}, "translation": {"human_reviewed": False}}}) + "\n").encode()
    with pytest.raises(ValueError, match="existing registered account"):
        import_study(db, "invented-account", manifest, raw)
    assert db.query(Evaluation).count() == 0
    owner = make_user(name="study-owner")
    first = import_study(db, owner.id, manifest, raw, accept_cases=True)
    assert first["question_count"] == 1 and first["evaluations"][0]["status"] == "draft"
    repeated = import_study(db, owner.id, manifest, raw, accept_cases=True)
    assert repeated["evaluations"][0]["reused"]
    assert db.query(Evaluation).count() == db.query(DatasetVersion).count() == db.query(CaseContribution).count() == 1
    assert db.query(DatasetVersion).one().cases[0]["metadata"]["source"]["document_id"] == "private-doc"
    manifest["evaluations"][0]["prompt"] = "Changed instructions"
    with pytest.raises(ValueError, match="different settings"):
        import_study(db, owner.id, manifest, raw)


def test_resource_migration_imports_once_and_keeps_community_rows(app, make_user, db):
    """Upgrading keeps reviewed suggestions and adds the directory beside them."""
    from alembic import command
    from alembic.config import Config
    import database
    from models.platform import ResourceSuggestion
    from service.resource_seed import INITIAL

    config = Config(str(ROOT / "alembic.ini"))
    owner = make_user(name="contributor")
    community = ResourceSuggestion(name="Digital Tengyur", url="https://example.org/tengyur", category="datasets",
        description="A searchable edition of the Tengyur.", user_id=owner.id, status="accepted")
    db.add(community)
    db.commit()
    identifier = community.id
    db.close()
    command.stamp(config, "c2d7e9f4a1b6")
    try:
        command.downgrade(config, "b8fa61ce37a2")
        with database.engine.connect() as connection:
            assert connection.execute(text("SELECT id FROM platform_resource_suggestion")).scalars().all() == [identifier]
        command.upgrade(config, "c2d7e9f4a1b6")
        with database.engine.connect() as connection:
            rows = connection.execute(text("SELECT id, slug, source, status FROM platform_resource_suggestion")).all()
        assert {row.slug for row in rows} == {row["id"] for row in INITIAL} | {None}
        assert [(row.id, row.source, row.status) for row in rows if row.slug is None] == [(identifier, None, "accepted")]
    finally:
        command.upgrade(config, "head")
