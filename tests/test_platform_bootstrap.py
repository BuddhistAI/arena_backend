"""Opt-in deployment import: bounded private bytes, hashes and real accounts."""
import copy
import hashlib
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_platform import provider, draft, publish, cases
from ports.object_storage import InMemoryObjectStorage, ObjectTooLarge, S3ObjectStorage
from service.platform_bootstrap import PREFIX, run_configured_study_import


def settings(storage, bundle, owner):
    raw = json.dumps(bundle).encode()
    key = PREFIX + "test-study.json"
    storage.put(key, raw)
    return {"PLATFORM_STUDY_IMPORT_KEY": key, "PLATFORM_STUDY_IMPORT_SHA256": hashlib.sha256(raw).hexdigest(), "PLATFORM_STUDY_IMPORT_OWNER_ID": owner}


@pytest.fixture
def bundle(client, user_headers, provider, db):
    from scripts.transfer_platform_study import export_study
    evaluation = publish(client, user_headers, draft(client, user_headers, participant_access="team", result_visibility="team"))
    cases(client, user_headers, evaluation)
    owner = user_headers["Authorization"].removeprefix("Bearer ")
    return export_study(db, owner, [evaluation["id"]], include_runs=False)


@pytest.fixture
def destination(bundle, db):
    import database
    from models import User
    engine = create_engine("sqlite://")
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as target:
        original = db.get(User, bundle["source_owner_id"])
        target.add(User(**{column.name: getattr(original, column.name) for column in User.__table__.columns}))
        target.commit()
    yield factory
    engine.dispose()


def test_bootstrap_is_inert_without_explicit_operator_configuration():
    def forbidden():
        raise AssertionError("Default-off bootstrap opened storage or database")
    assert run_configured_study_import(environ={}, storage_factory=forbidden, session_factory=forbidden) is None
    with pytest.raises(RuntimeError, match="together"):
        run_configured_study_import(environ={"PLATFORM_STUDY_IMPORT_KEY": PREFIX + "x"}, storage_factory=forbidden, session_factory=forbidden)


@pytest.mark.parametrize("kind", ["public-key", "outer-hash", "inner-hash", "invalid-json", "wrong-owner"])
def test_malformed_or_unverified_bootstrap_never_imports_rows(bundle, destination, kind):
    from models.platform import Evaluation
    storage = InMemoryObjectStorage()
    data = copy.deepcopy(bundle)
    if kind == "inner-hash":
        data["tables"]["platform_evaluation"][0]["name"] = "Tampered"
    config = settings(storage, data, bundle["source_owner_id"])
    if kind == "public-key":
        config["PLATFORM_STUDY_IMPORT_KEY"] = "evalai/public/not-a-study.json"
    if kind == "outer-hash":
        config["PLATFORM_STUDY_IMPORT_SHA256"] = "0" * 64
    if kind == "wrong-owner":
        config["PLATFORM_STUDY_IMPORT_OWNER_ID"] = "an-unregistered-account"
    if kind == "invalid-json":
        storage.put(config["PLATFORM_STUDY_IMPORT_KEY"], b"{not json")
        config["PLATFORM_STUDY_IMPORT_SHA256"] = hashlib.sha256(b"{not json").hexdigest()
    with pytest.raises(RuntimeError):
        run_configured_study_import(environ=config, storage_factory=lambda: storage, session_factory=destination)
    with destination() as db:
        assert db.query(Evaluation).count() == 0


def test_bootstrap_repeated_start_is_idempotent_and_never_queues_inference(bundle, destination, provider):
    from models.platform import Evaluation, AiRun
    storage = InMemoryObjectStorage()
    config = settings(storage, bundle, bundle["source_owner_id"])
    before = len(provider.calls)  # the fixture's own, from publishing the source
    first = run_configured_study_import(environ=config, storage_factory=lambda: storage, session_factory=destination)
    second = run_configured_study_import(environ=config, storage_factory=lambda: storage, session_factory=destination)
    assert first["rows_created"] > 0 and second["rows_created"] == 0
    assert second["rows_reused"] == first["rows_created"]
    with destination() as db:
        assert db.query(Evaluation).count() == 1 and db.query(AiRun).count() == 0
    assert len(provider.calls) == before


def test_missing_attributed_team_account_rolls_back_the_entire_bootstrap(bundle, destination, db, make_user, clock):
    from models import ArenaModel
    from models.platform import EvaluationMember, Evaluation
    from scripts.transfer_platform_study import export_study
    import uuid
    member = make_user(name="source-only-team-member")
    identifier = uuid.UUID(bundle["evaluation_ids"][0])
    db.add(EvaluationMember(evaluation_id=identifier, user_id=member.id, added_by=bundle["source_owner_id"], created_at=clock()))
    db.commit()
    extended = export_study(db, bundle["source_owner_id"], [identifier], include_runs=False)
    storage = InMemoryObjectStorage()
    config = settings(storage, extended, bundle["source_owner_id"])
    with pytest.raises(RuntimeError, match="No partial import"):
        run_configured_study_import(environ=config, storage_factory=lambda: storage, session_factory=destination)
    with destination() as target:
        assert target.query(Evaluation).count() == 0 and target.query(ArenaModel).count() == 0


@pytest.mark.parametrize("declared", [None, 100])
def test_s3_bootstrap_read_is_bounded_even_without_content_length(declared):
    class Body(io.BytesIO):
        def __init__(self):
            super().__init__(b"oversized")
            self.read_sizes = []
        def read(self, size=-1):
            self.read_sizes.append(size)
            return super().read(size)
    body = Body()
    response = {"Body": body}
    if declared is not None:
        response["ContentLength"] = declared
    client = SimpleNamespace(get_object=lambda **kwargs: response, exceptions=SimpleNamespace(NoSuchKey=KeyError))
    storage = S3ObjectStorage("private-test-bucket", client=client)
    with pytest.raises(ObjectTooLarge):
        storage.get_limited(PREFIX + "study", max_bytes=4)
    assert body.closed and body.read_sizes == ([] if declared else [5])


def test_two_postgres_replicas_bootstrap_once_without_row_races(bundle, db):
    import database
    from models.platform import Evaluation
    from scripts.transfer_platform_study import _models
    if db.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL advisory lock test")
    for model in reversed(list(_models().values())):
        db.query(model).delete(synchronize_session=False)
    db.commit()
    storage = InMemoryObjectStorage()
    config = settings(storage, bundle, bundle["source_owner_id"])
    barrier = threading.Barrier(2)
    def start():
        barrier.wait(timeout=5)
        return run_configured_study_import(environ=config, storage_factory=lambda: storage, session_factory=database.SessionLocal)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: start(), range(2)))
    assert sum(result["rows_created"] > 0 for result in results) == 1
    assert db.query(Evaluation).count() == 1
