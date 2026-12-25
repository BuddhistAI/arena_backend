"""The Alembic migration that adds the AI judge."""
from sqlalchemy import inspect

from test_skill_collections_migration import alembic_cfg  # noqa: F401


def test_upgrade_matches_the_models_and_may_run_twice(app, alembic_cfg):  # noqa: F811
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import database

    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "e4a9c2d7f6b3")
    assert not inspect(database.engine).has_table("platform_ai_judge")
    command.upgrade(alembic_cfg, "head")
    with database.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    assert [d for d in diffs if any(name in repr(d) for name in ("platform_ai_judge", "platform_judge_grade"))] == []

    # The app's create_all may have made everything before the migration ran.
    command.stamp(alembic_cfg, "e4a9c2d7f6b3")
    command.upgrade(alembic_cfg, "head")
