"""Build the Dataset of every live Challenge that has none.

One-off companion to Alembic revision c7e1a9d3f5b2, which adds
``challenge.dataset_key``. Challenges created since then get their Dataset on
create and edit; older ones have none, so their Download Dataset button is
missing until this runs. It reads each Challenge's stored Inputs and Media
Archive (never the Ground Truth), builds the Dataset with the Challenge's
Scorer and stores it under a new public key.

Dry run by default; pass ``--execute`` to build. Run from the arena_backend
root, with ``DATABASE_URL``, the AWS variables and ``S3_BUCKET_NAME`` set
(``.env`` is read):

    python -m scripts.build_challenge_datasets            # list
    python -m scripts.build_challenge_datasets --execute  # build

The Media Archive is read into memory (the storage port has no streaming
read), so run it where there is room for the largest archive.
"""

import argparse
import io
import sys
from typing import List, Optional

from sqlalchemy.orm import Session

from models.challenge import Challenge, Direction
from ports.object_storage import ObjectStorage
from service.challenge_data import ValidScorer
from service.challenge_dataset import store_dataset


def challenges_without_dataset(db: Session) -> List[Challenge]:
    """Live Challenges whose Dataset is not built, oldest first."""
    return (
        db.query(Challenge)
        .filter(Challenge.deleted_at.is_(None), Challenge.dataset_key.is_(None))
        .order_by(Challenge.created_at)
        .all()
    )


def build_missing_dataset(db: Session, storage: ObjectStorage, challenge: Challenge) -> str:
    """Build, store and record one Challenge's Dataset; returns its key."""
    media_archive = (
        io.BytesIO(storage.get(challenge.media_archive_key)) if challenge.media_archive_key else None
    )
    scorer = ValidScorer(
        name=challenge.scorer_name,
        label=challenge.scorer_label,
        direction=Direction(challenge.direction),
        params=challenge.scorer_params,
        package_version=challenge.package_version,
    )
    key = store_dataset(
        storage,
        challenge.id,
        inputs=storage.get(challenge.inputs_key),
        scorer=scorer,
        media_archive=media_archive,
    )
    challenge.dataset_key = key
    try:
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(key)
        raise
    return key


def main(
    argv: Optional[List[str]] = None,
    db: Optional[Session] = None,
    storage: Optional[ObjectStorage] = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--execute", action="store_true", help="build the Datasets (default: dry run, list only)")
    args = parser.parse_args(argv)
    if db is None or storage is None:
        from dotenv import load_dotenv

        load_dotenv()
        from database import SessionLocal
        from ports.object_storage import get_object_storage

        db = db or SessionLocal()
        storage = storage or get_object_storage()

    challenges = challenges_without_dataset(db)
    for challenge in challenges:
        print(f"{challenge.id}  {challenge.title}")
    if not args.execute:
        print(f"Dry run: {len(challenges)} Challenge(s) have no Dataset. Pass --execute to build them.")
        return 0

    failed = 0
    for challenge in challenges:
        try:
            key = build_missing_dataset(db, storage, challenge)
        except Exception as exc:  # report and go on with the others
            failed += 1
            print(f"FAILED {challenge.id}: {exc}", file=sys.stderr)
        else:
            print(f"built {challenge.id} -> {key}")
    print(f"Built {len(challenges) - failed} Dataset(s); {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
