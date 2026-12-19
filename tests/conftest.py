"""API test harness for arena_backend.

Tests talk to the app through FastAPI's TestClient, backed by a real Postgres
database named by ``TEST_DATABASE_URL``. The schema is rebuilt from the models
once per run and every table is emptied after each test.

Authentication is replaced by a stand-in that treats the bearer token as a
user id, so ``headers_for(user)`` signs a request in as that user;
``admin_headers`` and ``user_headers`` sign in a fresh admin or user, and a
request without headers comes from an anonymous visitor.

The outside world is faked: ``storage`` (object storage), ``repo_host``
(Challenge Repos), ``skill_source`` (GitHub, for skills), ``model_gateway``
(OpenRouter), ``sandbox`` (the script runner) and ``clock`` (now). Background work runs only when a test
drains ``sync_worker``, ``submission_worker`` or ``battle_worker``.
"""

import os
from urllib.parse import urlparse

import pytest


def pytest_configure(config):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        raise pytest.UsageError(
            "Set TEST_DATABASE_URL to a disposable Postgres database, e.g. "
            "postgresql://openpecha:openpecha@localhost:5432/arena_test_01"
        )
    # The harness drops and recreates the public schema, so refuse any
    # database whose name does not say it is for tests.
    if "test" not in urlparse(url).path.lower():
        raise pytest.UsageError(
            f"TEST_DATABASE_URL must name a test database (got {url!r})"
        )
    # database.py builds its engine from DATABASE_URL at import time.
    os.environ["DATABASE_URL"] = url
    os.environ["ENABLE_BACKGROUND_WORKERS"] = "false"
    os.environ["AUTO_CREATE_SCHEMA"] = "false"
    # Uploaded development settings must never become test credentials or
    # policy inputs. Individual configuration tests explicitly override these.
    for name, value in {
        "ARENA_DAILY_BATTLE_LIMIT": "10", "ARENA_MODEL_PROVIDERS": "[]", "OPENROUTER_API_KEY": "",
        "PLATFORM_AI_ANSWER_MAX_TOKENS": "2048", "PLATFORM_AI_ANSWER_REASONING_OVERRIDES": "{}",
        "ARENA_HUMAN_MAX_TOKENS": "", "ARENA_HUMAN_REASONING_OVERRIDES": "{}",
        "ARENA_COMPLETION_TIMEOUT_SECONDS": "120",
        "CLOUDFLARE_RUNNER_URL": "", "CLOUDFLARE_RUNNER_TOKEN": "",
        "MONLAM_API_KEY": "", "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
        "S3_BUCKET_NAME": "testing", "AWS_REGION": "us-east-1", "AUTH0_DOMAIN": "auth.test",
        "AUTH0_AUDIENCE": "https://api.test", "GITHUB_APP_PRIVATE_KEY": "", "GITHUB_APP_ID": "",
        "GITHUB_APP_INSTALLATION_ID": "", "REDIS_URL": "redis://127.0.0.1:6379/15",
    }.items():
        os.environ[name] = value


def pytest_collection_modifyitems(config, items):
    """SQLite is an explicit, socket-free fallback, not a Postgres certification."""
    if os.environ.get("TEST_DATABASE_URL", "").startswith("sqlite:"):
        for item in items:
            if "migration" in item.path.name:
                item.add_marker(pytest.mark.skip(reason="PostgreSQL migration test requires a PostgreSQL test database"))
            if item.name in {"test_two_votes_at_once_that_share_an_arena_model_both_count", "test_two_starts_at_once_with_one_battle_left_never_both_pass"}:
                item.add_marker(pytest.mark.skip(reason="PostgreSQL row-lock concurrency assertion; SQLite ignores SELECT FOR UPDATE"))


@pytest.fixture(scope="session")
def app():
    from sqlalchemy import text

    import database
    import models  # noqa: F401  registers every table on Base.metadata

    if database.engine.dialect.name == "sqlite":
        import uuid
        from sqlalchemy import inspect
        from sqlalchemy.orm import Session, sessionmaker
        class SQLiteTestSession(Session):
            def get(self, entity, ident, **kwargs):
                columns = inspect(entity).primary_key
                if isinstance(ident, str) and len(columns) == 1 and getattr(columns[0].type, "as_uuid", False):
                    ident = uuid.UUID(ident)
                return super().get(entity, ident, **kwargs)
        database.SessionLocal = sessionmaker(bind=database.engine, class_=SQLiteTestSession, autocommit=False, autoflush=False)
        database.Base.metadata.drop_all(bind=database.engine)
    else:
        with database.engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
    database.Base.metadata.create_all(bind=database.engine)

    # Cache is not the subject of these DB/API tests. Keep them offline in
    # both modes and avoid imported settings ever contacting a live cache.
    import redis_client
    class EmptyCache:
        def get(self, key): return None
        def setex(self, *args): return True
        def delete(self, *args): return 0
        def keys(self, *args): return []
        def ping(self): return True
        def flushall(self): return True
        def info(self): return {}
        def dbsize(self): return 0
    redis_client.redis_client.redis_client = EmptyCache()

    import main

    return main.app


@pytest.fixture(autouse=True)
def _clean_tables(app):
    yield
    import database

    with database.engine.begin() as conn:
        if database.engine.dialect.name == "sqlite":
            for table in reversed(database.Base.metadata.sorted_tables):
                conn.execute(table.delete())
        else:
            tables = ", ".join(f'"{t.name}"' for t in database.Base.metadata.sorted_tables)
            conn.exec_driver_sql(f"TRUNCATE {tables} RESTART IDENTITY CASCADE")
    # Production never deletes a dataset version, so counts are remembered;
    # emptying the tables between tests is the one thing that does.
    from service import platform_catalogue

    platform_catalogue._dataset_sizes.clear()


@pytest.fixture
def db(app):
    """A session on the test database, for setup the API cannot do."""
    import database

    session = database.SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _test_client(app):
    """Starlette 0.32's TestClient passes ``app=`` to httpx.Client, which
    httpx 0.28 (pinned in requirements.txt) no longer accepts. A mixin placed
    between the two in the MRO drops that argument."""
    import httpx
    from fastapi.testclient import TestClient

    class _DropAppArgument(httpx.Client):
        def __init__(self, *args, app=None, **kwargs):
            super().__init__(*args, **kwargs)

    class ApiTestClient(TestClient, _DropAppArgument):
        pass

    return ApiTestClient(app)


@pytest.fixture
def storage():
    """The in-memory object storage the API writes to during a test."""
    from ports.object_storage import InMemoryObjectStorage

    return InMemoryObjectStorage()


@pytest.fixture
def repo_host():
    """The in-memory challenge repo host the API publishes to during a test."""
    from ports.repo_host import InMemoryRepoHost

    return InMemoryRepoHost()


@pytest.fixture
def skill_source():
    """The in-memory GitHub the API reads skills from during a test.
    ``skill_source.add_repo(owner, repo, files)`` puts a repo on it."""
    from ports.skill_source import InMemorySkillSource

    return InMemorySkillSource()


@pytest.fixture
def model_gateway():
    """The in-memory model gateway the API asks instead of OpenRouter during
    a test. Set ``model_gateway.models`` to the models OpenRouter lists."""
    from ports.model_gateway import InMemoryModelGateway

    return InMemoryModelGateway()


@pytest.fixture
def sandbox():
    """The in-memory sandbox that stands in for the script runner during a
    test. ``sandbox.script(path, outcome)`` says how a script ends."""
    from ports.sandbox import InMemorySandbox

    return InMemorySandbox()


@pytest.fixture
def clock():
    """The clock the API and the workers read "now" from during a test.
    ``clock.set(...)`` and ``clock.advance(...)`` move it."""
    from ports.clock import FakeClock

    return FakeClock()


@pytest.fixture
def submission_queue():
    """The queue the API puts submissions on during a test. Nothing takes
    work off it until the test drains ``submission_worker``."""
    from submission_worker import SubmissionQueue

    return SubmissionQueue()


@pytest.fixture
def submission_worker(app, submission_queue, storage, clock):
    """The submission worker, storing to the in-memory object storage. Tests
    call ``submission_worker.drain()`` to run every queued submission to
    completion on the test's thread."""
    import database
    from submission_worker import SubmissionWorker

    return SubmissionWorker(
        submission_queue=submission_queue, session_factory=database.SessionLocal, storage=storage, clock=clock
    )


@pytest.fixture
def battle_queue():
    """The queue the API puts started Battles on during a test. Nothing
    generates them until the test drains ``battle_worker``."""
    from battle_worker import BattleQueue

    return BattleQueue()


@pytest.fixture
def battle_worker(app, battle_queue, model_gateway, clock, storage, sandbox):
    """The Battle generation worker, asking the in-memory model gateway and
    reading the test's clock. Tests call ``battle_worker.drain()`` to
    generate every queued Battle on the test's thread, and
    ``battle_worker.sweep_stuck_battles()`` to run the stuck-Battle sweep."""
    import database
    from battle_worker import BattleWorker

    return BattleWorker(
        battle_queue=battle_queue,
        session_factory=database.SessionLocal,
        gateway=model_gateway,
        clock=clock,
        storage=lambda: storage,
        sandbox=lambda: sandbox,
    )


@pytest.fixture
def client(app, storage, repo_host, model_gateway, submission_queue, battle_queue, clock, skill_source, sandbox):
    from fastapi import Depends, HTTPException
    from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

    import auth
    from battle_worker import get_battle_queue
    from database import get_db
    from models.user import User
    from ports.clock import get_clock
    from ports.model_gateway import get_model_gateway, get_model_gateway_lazily
    from ports.object_storage import get_object_storage, get_object_storage_lazily
    from ports.sandbox import get_sandbox_lazily
    from ports.skill_source import get_skill_source
    from ports.repo_host import get_repo_host
    from submission_worker import get_submission_queue

    def authenticate_by_user_id(
        credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer()),
        db=Depends(get_db),
    ):
        user = db.get(User, credentials.credentials)
        if user is None:
            raise HTTPException(status_code=401, detail="Authentication failed")
        return user

    def optional_user_by_id(
        credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer(auto_error=False)),
        db=Depends(get_db),
    ):
        return None if credentials is None else authenticate_by_user_id(credentials, db)

    app.dependency_overrides[auth.authenticate] = authenticate_by_user_id
    app.dependency_overrides[auth.get_optional_user] = optional_user_by_id
    app.dependency_overrides[get_object_storage] = lambda: storage
    app.dependency_overrides[get_object_storage_lazily] = lambda: (lambda: storage)
    app.dependency_overrides[get_sandbox_lazily] = lambda: (lambda: sandbox)
    app.dependency_overrides[get_skill_source] = lambda: skill_source
    app.dependency_overrides[get_repo_host] = lambda: repo_host
    app.dependency_overrides[get_model_gateway] = lambda: model_gateway
    app.dependency_overrides[get_model_gateway_lazily] = lambda: (lambda: model_gateway)
    app.dependency_overrides[get_submission_queue] = lambda: submission_queue
    app.dependency_overrides[get_battle_queue] = lambda: battle_queue
    app.dependency_overrides[get_clock] = lambda: clock
    # Not used as a context manager, so startup hooks (background workers,
    # cache cleanup) do not run during tests.
    yield _test_client(app)
    app.dependency_overrides.clear()


@pytest.fixture
def initial_resources(db):
    """The Resources entries every installation starts with."""
    from service.resource_seed import seed

    seed(db.connection())
    db.commit()


@pytest.fixture
def make_user(db):
    """Create a user with the given role and return it."""
    from models.user import User

    def _make_user(role="user", name=None):
        name = name or f"{role}-{db.query(User).count() + 1}"
        user = User(id=f"auth0|{name}", username=name, email=f"{name}@example.org", role=role)
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    return _make_user


def headers_for(user):
    """Request headers that sign a request in as ``user``."""
    return {"Authorization": f"Bearer {user.id}"}


@pytest.fixture(name="headers_for")
def headers_for_fixture():
    """``headers_for(user)`` as a fixture, so test modules need no import."""
    return headers_for


@pytest.fixture
def admin_headers(make_user):
    return headers_for(make_user("admin"))


@pytest.fixture
def user_headers(make_user):
    return headers_for(make_user("user"))


@pytest.fixture
def make_sync_worker(app, storage, repo_host, clock):
    """``make_sync_worker(**options)`` builds a Sync Worker that publishes to
    the in-memory repo host and reads the test's clock, e.g. with a lower
    committed-Inputs limit."""
    import database
    from sync_worker import SyncWorker

    def _make_sync_worker(**options):
        options.setdefault("clock", clock)
        return SyncWorker(
            session_factory=database.SessionLocal, storage=storage, repo_host=repo_host, **options
        )

    return _make_sync_worker


@pytest.fixture
def sync_worker(make_sync_worker):
    """The Sync Worker with its production settings. Tests call
    ``sync_worker.drain()`` to run it until no sync work is left."""
    return make_sync_worker()
