from cryptography.fernet import Fernet
import pytest
from test_platform import draft, publish, provider, MODELS
from test_battle_start import start_battle
from models.funding import Charge, Credential
from service import funding


@pytest.fixture
def funded(client, provider, admin_headers, user_headers, monkeypatch):
    monkeypatch.setenv("STUDIO_KEY_ENCRYPTION", Fernet.generate_key().decode())
    monkeypatch.setattr("routers.funding.check_key", lambda key: {"valid": True})
    monkeypatch.setattr(funding, "gateway", lambda key: provider)
    limits = dict(allowance=1, models=MODELS, daily=10, monthly_usd=10, evaluation_usd=5,
                  user_usd=8, input_price=1, output_price=5)
    assert client.put("/platform/funding/admin", headers=admin_headers, json=limits).is_success
    result = client.post("/platform/funding/key/save?platform=true", headers=admin_headers,
                         json={"key": "test-provider-secret-key"})
    assert result.json() == {"key": "••••-key"}
    return publish(client, user_headers, draft(client, user_headers, methods=["human"],
        configurations=[dict(name="first", model_id=MODELS[0]),
                        dict(name="second", model_id=MODELS[0], prompt="Use short sentences.")]))


def test_personal_and_staff_scopes(client, funded, user_headers, admin_headers, db, battle_worker, provider):
    root = "/platform/funding"
    assert client.get(root+"/admin", headers=user_headers).status_code == 403
    assert client.post(root+"/key/revoke?platform=true", headers=user_headers).status_code == 403
    assert "test-provider" not in db.query(Credential).one().ciphertext
    path = root+"/evaluation/"+funded["id"]
    assert client.get(path, headers=admin_headers).status_code == 404
    personal = {"source": "personal", "budget": 10}
    assert client.put(path, headers=user_headers, json=personal).status_code == 409
    assert client.post(root+"/key/save", headers=user_headers, json={"key":"personal-sample-key"}).is_success
    assert client.put(path, headers=user_headers, json=personal).is_success
    assert start_battle(client, user_headers, funded["arena_id"]).status_code == 202
    assert client.post(root+"/key/revoke", headers=user_headers).is_success
    battle_worker.drain()
    assert not provider.calls
    assert db.query(Charge).one().state == "released"
    assert start_battle(client, user_headers, funded["arena_id"]).status_code == 409


def test_credits(client, funded, user_headers, db, battle_worker, provider, admin_headers):
    start = start_battle(client, user_headers, funded["arena_id"])
    assert start.status_code == 202, start.text
    assert start_battle(client, admin_headers, funded["arena_id"]).status_code == 402
    battle_worker.drain()
    assert len(provider.calls) == 2
    assert sum("Use short sentences." in call.system for call in provider.calls) == 1
    charge = db.query(Charge).one()
    assert charge.state == "settled" and charge.amount < charge.reserved
    assert client.get("/platform/funding", headers=user_headers).json()["remaining"] == 0


def test_sponsorship(client, funded, user_headers, admin_headers, db, battle_worker):
    root = "/platform/funding"
    assert client.post(root+"/admin/grants", headers=admin_headers, json=dict(
        target="evaluation", identifier=funded["id"], credits=1, usd=1)).is_success
    assert client.put(root+"/evaluation/"+funded["id"], headers=user_headers,
                      json={"source":"sponsored"}).is_success
    assert start_battle(client, admin_headers, funded["arena_id"]).status_code == 202
    battle_worker.drain()
    assert db.query(Charge).one().source == "sponsored"
    assert client.get(root, headers=user_headers).json()["remaining"] == 1
    assert start_battle(client, user_headers, funded["arena_id"]).status_code == 402


def test_concurrent_admission(client, funded, user_headers, admin_headers, db):
    from concurrent.futures import ThreadPoolExecutor
    if db.bind.dialect.name != "postgresql":
        pytest.skip("needs row locks")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda h: start_battle(client, h, funded["arena_id"]).status_code,
                                [user_headers, admin_headers]))
    assert sorted(results) == [202, 402]
    assert db.query(Charge).count() == 1


def test_incomplete_usage_and_duplicate_claim(client, funded, user_headers, db, admin_headers):
    from models import Battle
    from decimal import Decimal
    assert start_battle(client, user_headers, funded["arena_id"]).status_code == 202
    battle = db.query(Battle).one()
    assert funding.claim(db, battle)
    db.commit()
    assert funding.claim(db, battle) is False
    battle.cost_usd_a = Decimal("0.003")
    funding.settle(db, battle)
    db.commit()
    funding.settle(db, battle)
    row = db.query(Charge).one()
    assert row.state == "uncertain" and row.amount == row.reserved
    path = f"/platform/funding/admin/settle/{battle.id}"
    db.commit()  # Release the duplicate-claim lock before the API opens its own session.
    assert client.post(path, headers=user_headers, json={"billed_usd":0}).status_code == 403
    assert client.post(path, headers=admin_headers, json={"billed_usd":0}).status_code == 422
    assert client.post(path, headers=admin_headers, json={"billed_usd":0.003}).is_success
    assert client.post(path, headers=admin_headers, json={"billed_usd":0.003}).status_code == 409


def test_migration_preserves_usage(client, funded, user_headers, db):
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("meter", next(Path("alembic/versions").glob("e4d07*.py")))
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert start_battle(client, user_headers, funded["arena_id"]).status_code == 202
    with Operations.context(MigrationContext.configure(db.connection())):
        migration.upgrade()
    assert db.query(Charge).one().state == "reserved"


def test_funded_judge_choice(client, user_headers, admin_headers, funded, provider, db, clock):
    from test_platform import cases, queue_run, drain_ai, JUDGE
    from models.funding import RunFunding
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    path = "/platform/evaluations/" + evaluation["id"] + "/runs"
    assert client.post(path, headers=user_headers, json={"budget_usd": 1, "max_pairs": 2}).status_code == 403
    root = "/platform/funding"
    assert client.post(root+"/key/save", headers=user_headers, json={"key":"personal-sample-key"}).is_success
    assert client.put(root+"/evaluation/"+evaluation["id"], headers=user_headers,
                      json={"source":"personal", "budget":1}).is_success
    queue_run(client, user_headers, evaluation, judge_model_ids=[JUDGE])
    assert db.query(RunFunding).one().source == "personal"
    drain_ai(provider, clock)
    assert JUDGE in {call.model_id for call in provider.calls}
    assert client.get(root, headers=user_headers).json()["usage"]["personal"] > 0
