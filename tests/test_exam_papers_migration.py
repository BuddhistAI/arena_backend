"""The Alembic migration that adds ``platform_paper`` and the paper and
shared-answer columns of ``platform_evaluation``."""

from sqlalchemy import inspect

from test_model_assistant_migration import alembic_cfg  # noqa: F401
import pytest

REVISION, BEFORE = "a7d2e5c8f1b4", "c6f1a8e3d2b9"
COLUMNS = {"paper_id", "paper_version", "shared_answers", "shared_run_id"}


def _columns(table="platform_evaluation"):
    import database

    return {column["name"] for column in inspect(database.engine).get_columns(table)}


def _tables():
    import database

    return inspect(database.engine).get_table_names()


@pytest.fixture
def before_the_migration(app, alembic_cfg):  # noqa: F811
    from alembic import command

    command.stamp(alembic_cfg, "head")
    command.downgrade(alembic_cfg, BEFORE)
    yield
    command.upgrade(alembic_cfg, "head")


def test_downgrade_removes_papers_and_upgrade_restores_them(before_the_migration, alembic_cfg):  # noqa: F811
    from alembic import command
    from models.platform import Paper

    assert not COLUMNS & _columns() and "platform_paper" not in _tables()
    command.upgrade(alembic_cfg, REVISION)
    assert COLUMNS <= _columns()
    # Columns that later migrations add are not there yet.
    assert _columns("platform_paper") == {column.name for column in Paper.__table__.columns} - {"writing_rules", "made_from"}
    # Running it again over what create_all already made changes nothing.
    command.stamp(alembic_cfg, BEFORE)
    command.upgrade(alembic_cfg, REVISION)


def test_older_versions_have_a_table_of_their_own(before_the_migration, alembic_cfg):  # noqa: F811
    from alembic import command
    from models.platform import PaperVersion

    command.upgrade(alembic_cfg, REVISION)
    assert "platform_paper_version" not in _tables()
    for _ in range(2):
        command.upgrade(alembic_cfg, "b8e4f2a6c9d1")
        assert _columns("platform_paper_version") == {column.name for column in PaperVersion.__table__.columns}
        command.stamp(alembic_cfg, REVISION)
