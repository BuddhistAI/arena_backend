"""The scoring timestamp is additive and never guesses historical finish times."""
import uuid
from pathlib import Path

from sqlalchemy import inspect, text

from challenge_setup import category  # noqa: F401
from test_model_submission import challenge, participant, submit

ROOT = Path(__file__).resolve().parents[1]


def test_scoring_timestamp_migration_preserves_old_scores_and_adopts_create_all(
    app, client, challenge, participant, headers_for, submission_worker, db,
):
    from alembic import command
    from alembic.config import Config
    import database
    response = submit(client, headers_for(participant), challenge)
    assert response.status_code == 202, response.text
    identifier = uuid.UUID(response.json()["id"])
    submission_worker.drain()
    # Release the fixture user read lock before the package FK is dropped.
    db.rollback()
    config = Config(str(ROOT / "alembic.ini"))
    command.stamp(config, "head")
    try:
        command.downgrade(config, "b8d2f4a6c0e1")
        assert "scored_at" not in {column["name"] for column in inspect(database.engine).get_columns("submission")}
        with database.engine.connect() as connection:
            prior = connection.execute(text("SELECT status, headline_metric FROM submission WHERE id = :id"), {"id": identifier}).one()
        command.upgrade(config, "head")
        column = next(column for column in inspect(database.engine).get_columns("submission") if column["name"] == "scored_at")
        assert column["nullable"]
        with database.engine.connect() as connection:
            current = connection.execute(text("SELECT status, headline_metric, scored_at FROM submission WHERE id = :id"), {"id": identifier}).one()
        assert tuple(current[:2]) == tuple(prior)
        assert current.scored_at is None
        command.stamp(config, "b8d2f4a6c0e1")
        command.upgrade(config, "head")
    finally:
        command.upgrade(config, "head")
