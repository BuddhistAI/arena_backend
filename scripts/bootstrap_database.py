"""Explicit first installation only; never stamp an existing database.

The historical Alembic chain starts from an older, pre-existing schema. An
empty installation therefore creates the current metadata and records that
baseline, while existing installations must use `alembic upgrade head`.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def bootstrap(engine, config):
    from alembic import command
    from sqlalchemy import inspect
    import models  # noqa: F401: registers every table in Base.metadata
    from database import Base
    from service.resource_seed import seed

    with engine.begin() as connection:
        if inspect(connection).get_table_names():
            raise ValueError("The database is not empty. Use alembic upgrade head; no tables or migration records were changed.")
        Base.metadata.create_all(connection)
        seed(connection)
        prior = config.attributes.get("connection")
        config.attributes["connection"] = connection
        try:
            command.stamp(config, "head")
        finally:
            if prior is None:
                config.attributes.pop("connection", None)
            else:
                config.attributes["connection"] = prior


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--empty-database", action="store_true", required=True,
                        help="Explicitly initialize the empty database configured by DATABASE_URL.")
    parser.parse_args()
    from alembic.config import Config
    from database import engine
    try:
        bootstrap(engine, Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")))
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    print("Initialized the empty database at the current schema. It lists the initial Resources entries. No users, evaluations or inference calls were created.")


if __name__ == "__main__":
    main()
