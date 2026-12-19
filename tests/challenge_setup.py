"""Setup for tests that need a Challenge (a benchmark with Inputs, Ground
Truth, an optional Media Archive and a Scorer). The admin API that once
created them is gone, so ``create_challenge`` stores one the way it did:
the files validated against the Scorer, the Inputs and Media Archive under
public keys, the Ground Truth under a private one, the Dataset built from
the public files, and the repo sync queued.
"""

import io
import json
import uuid

import pytest

from arena_setup import Answer


def jsonl(*rows):
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()


OCR_INPUTS = jsonl(
    {"id": "p1", "input": "page 1", "media": "images/p1.png"},
    {"id": "p2", "input": "page 2", "media": "images/p2.png"},
)
OCR_GROUND_TRUTH = jsonl({"id": "p1", "reference": "ཀ"}, {"id": "p2", "reference": "ཁ"})


@pytest.fixture
def category(db, make_user):
    from models import Category

    owner = make_user("admin", name="category-owner")
    category = Category(name="OCR", created_by=owner.id, updated_by=owner.id)
    db.add(category)
    db.commit()
    db.refresh(category)
    return category


def _storage(client):
    from ports.object_storage import get_object_storage

    return client.app.dependency_overrides[get_object_storage]()


def create_challenge(
    client,
    headers,
    category,
    *,
    title="Tibetan OCR",
    scorer_name="cer",
    scorer_params="{}",
    inputs=None,
    ground_truth=None,
    media_archive=None,
):
    """A new Challenge created by the user ``headers`` sign in, as the admin
    reads it (``ChallengeAdminRead``)."""
    import database
    from models import Challenge
    from ports.object_storage import private_key, public_key
    from routers.challenge import repo_name_for
    from schemas.challenge import ChallengeAdminRead
    from service.challenge_data import validate_challenge_data
    from service.challenge_dataset import store_dataset

    inputs = jsonl({"id": "1", "input": "x"}, {"id": "2", "input": "y"}) if inputs is None else inputs
    ground_truth = (
        jsonl({"id": "1", "reference": "ཀ"}, {"id": "2", "reference": "ཁ"})
        if ground_truth is None
        else ground_truth
    )
    validated = validate_challenge_data(
        inputs=inputs,
        ground_truth=ground_truth,
        scorer_name=scorer_name,
        scorer_params=scorer_params,
        media_archive=io.BytesIO(media_archive) if media_archive is not None else None,
        max_media_archive_bytes=100 * 1024 * 1024,
    )
    storage = _storage(client)
    challenge_id = uuid.uuid4()

    def put(make_key, filename, body, content_type):
        key = make_key("challenges", str(challenge_id), uuid.uuid4().hex, filename)
        storage.put(key, io.BytesIO(body), content_type=content_type)
        return key

    keys = {
        "inputs_key": put(public_key, "inputs.jsonl", inputs, "application/jsonl"),
        "ground_truth_key": put(private_key, "ground_truth.jsonl", ground_truth, "application/jsonl"),
    }
    if media_archive is not None:
        keys["media_archive_key"] = put(public_key, "media.zip", media_archive, "application/zip")
    keys["dataset_key"] = store_dataset(
        storage,
        challenge_id,
        inputs=inputs,
        scorer=validated,
        media_archive=io.BytesIO(media_archive) if media_archive is not None else None,
    )
    with database.SessionLocal() as db:
        challenge = Challenge(
            id=challenge_id,
            title=title,
            category_id=category.id,
            image_uri="https://img.test/ocr.png",
            description="Read the woodblock.",
            status="active",
            created_by=headers["Authorization"].removeprefix("Bearer "),
            repo_name=repo_name_for(title, challenge_id),
            **keys,
        )
        challenge.apply_scorer(validated)
        challenge.queue_sync()
        db.add(challenge)
        db.commit()
        db.refresh(challenge)
        return Answer(201, ChallengeAdminRead.model_validate(challenge).model_dump(mode="json"))


def admin_read(client, challenge):
    """The admin view of a Challenge (storage keys, last sync error...), read
    by the admin who created it."""
    headers = {"Authorization": f"Bearer {challenge['created_by']}"}
    response = client.get(f"/challenges/admin/{challenge['id']}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def set_columns(db, challenge_id, **values):
    """Setup the API cannot do: the Sync Worker and RFC 2's first Submission
    set these."""
    from models import Challenge

    row = db.get(Challenge, challenge_id)
    for name, value in values.items():
        setattr(row, name, value)
    db.commit()


def zip_of(*names):
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"\x89PNG fake image " + name.encode())
    return buffer.getvalue()
