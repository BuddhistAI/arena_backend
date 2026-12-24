"""The Alembic migration that adds drafts of texts."""
from sqlalchemy import inspect

from test_skill_collections_migration import alembic_cfg  # noqa: F401

REVISION = "a1c5e9d3b7f2"


def test_upgrade_matches_the_models_and_may_run_twice(app, alembic_cfg):  # noqa: F811
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "d8b2f6a4c1e7")
    assert not inspect(database.engine).has_table("platform_draft")
    command.upgrade(alembic_cfg, REVISION)
    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if "platform_draft" in repr(d)] == []

    # The app's create_all may have made everything before the migration ran.
    command.stamp(alembic_cfg, "d8b2f6a4c1e7")
    command.upgrade(alembic_cfg, "head")
