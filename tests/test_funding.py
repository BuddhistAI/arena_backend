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


def test_team_pool(client, funded, user_headers, admin_headers):
    root = "/platform/funding"
    grant = dict(target="team", identifier="Translators", credits=3, usd=5,
                 members=[user_headers["Authorization"].split()[1]])
    assert client.post(root+"/admin/grants", headers=user_headers, json=grant).status_code == 403
    assert client.post(root+"/admin/grants", headers=admin_headers, json=grant).is_success
    path = root+"/evaluation/"+funded["id"]+"/transfer"
    body = dict(team="Translators", credits=2, usd=4)
    assert client.post(path, headers=admin_headers, json=body).status_code == 404
    assert client.post(path, headers=user_headers, json=body).json()["remaining"] == 2
    assert client.post(path, headers=user_headers, json=body).status_code == 402


from challenge_setup import category  # noqa: F401


def test_generate_and_score(client, funded, user_headers, category, provider, db, storage, submission_queue, submission_worker, clock):
    import uuid
    from test_platform import benchmark
    from service import predictions
    from models import Submission
    study = benchmark(client, user_headers, category)
    path = "/platform/evaluations/"+study["id"]+"/predictions"
    args = dict(request_id=str(uuid.uuid4()), name="Test", model_id=MODELS[0], budget_usd=2)
    provider.script(MODELS[0], output="bodhisattva")
    result = client.post(path, json=args, headers=user_headers)
    assert result.status_code == 202, result.text
    assert client.post(path, json=args, headers=user_headers).json()["id"] == args["request_id"]
    predictions.process(db, storage, submission_queue, clock)
    assert len(provider.calls) == 1 and "bodhisattva" not in provider.calls[0].user
    assert submission_worker.drain() == 1
    db.expire_all()
    assert db.query(Submission).one().headline_metric == 0
    assert client.get(path, headers=user_headers).json()[0]["status"] == "submitted"


def test_skill_stays_until_its_predictions_finish(client, funded, user_headers, category, provider, db, storage, submission_queue, clock):
    import uuid
    from test_configurations import upload
    from test_platform import benchmark
    from service import predictions
    study = benchmark(client, user_headers, category)
    skill = upload(client, user_headers).json()
    path = "/platform/evaluations/"+study["id"]+"/predictions"
    args = dict(request_id=str(uuid.uuid4()), name="Test", model_id=MODELS[0], budget_usd=2, package_id=skill["id"])
    result = client.post(path, json=args, headers=user_headers)
    assert result.status_code == 202, result.text
    package = "/platform/packages/"+skill["id"]
    refused = client.delete(package, headers=user_headers)
    assert refused.status_code == 409 and "Predictions are being generated" in refused.json()["detail"]
    predictions.process(db, storage, submission_queue, clock)
    assert client.delete(package, headers=user_headers).status_code == 204
    # The finished job still says which version it used.
    assert client.get(path, headers=user_headers).json()[0]["package_hash"] == skill["digest"]


def test_independent_judge_before_staff_activation(client, user_headers, provider, monkeypatch, db, clock):
    import json

    from test_routing_model_gateway import MONLAM
    from test_platform import cases, drain_ai, queue_run
    from service.studio_providers import MeteredAdapter
    from ports.provider_config import parse_provider_config
    from ports.model_gateway import Completion, Usage
    from decimal import Decimal
    monkeypatch.setenv("STUDIO_KEY_ENCRYPTION", Fernet.generate_key().decode())
    monkeypatch.setenv("STUDIO_FUNDING", "studio")
    monkeypatch.setenv("ARENA_MODEL_PROVIDERS", json.dumps([MONLAM]))
    monkeypatch.setattr("routers.funding.check_key", lambda value: True)
    monkeypatch.setattr(funding, "gateway", lambda key: provider)
    custom = parse_provider_config(json.dumps([MONLAM]))[0].gateway_models()[0]
    provider.models = [*provider.models, custom]
    study = publish(client, user_headers, draft(client, user_headers, methods=["ai"],judge_model_ids=[custom.id]))
    cases(client, user_headers, study)
    root = "/platform/funding"
    assert client.post(root+"/key/save",headers=user_headers,json={"key":"personal-router-test"}).is_success
    assert client.put(root+"/evaluation/"+study["id"],headers=user_headers,json={"source":"personal","budget":5}).is_success
    url = "/platform/evaluations/"+study["id"]+"/runs"
    assert client.post(url,headers=user_headers,json={"budget_usd":1,"max_pairs":2}).status_code == 409
    assert client.post(root+"/key/save?provider=Monlam",headers=user_headers,json={"key":"personal-monlam-test"}).is_success
    called = []
    def complete(self, model_id, *args, **kwargs):
        called.append((model_id,self._api_key))
        return Completion(output='{"verdict":"a","reason":"More accurate."}',usage=Usage(8,5,Decimal("0.00002"),model_id,"Monlam"))
    monkeypatch.setattr(MeteredAdapter,"complete",complete)
    run = queue_run(client,user_headers,study)
    drain_ai(provider,clock)
    assert called and set(called) == {(custom.id,"personal-monlam-test")}
    assert not any(c.model_id == custom.id for c in provider.calls)
    assert client.get("/platform/runs/"+run["id"],headers=user_headers).json()["status"] == "completed"


def test_challenge_made_outside_studio(client, funded, user_headers, admin_headers, db):
    """Studio names it ``arena:<uuid>``: reading its funding changes nothing,
    and saving a source adopts it."""
    from models import Evaluation
    from arena_setup import create_arena_challenge
    root = "/platform/funding"
    arena = create_arena_challenge(client, admin_headers, model_ids=MODELS[:2]).json()
    path = f"{root}/evaluation/arena:{arena['id']}"
    stored = db.query(Evaluation).filter_by(arena_id=arena["id"])

    plan = client.get(path, headers=admin_headers)
    assert plan.status_code == 200, plan.text
    assert (plan.json()["source"], plan.json()["budget"]) == ("credits", 0)
    assert client.get(path, headers=user_headers).status_code == 404
    assert client.get(f"{root}/evaluation/not-an-id", headers=admin_headers).status_code == 404
    personal = {"source": "personal", "budget": 3}
    assert client.put(path, headers=admin_headers, json=personal).status_code == 409
    assert client.put(path, headers=admin_headers, json={"source": "sponsored"}).status_code == 403
    assert stored.count() == 0

    assert client.post(root+"/key/save", headers=admin_headers, json={"key": "personal-sample-key"}).is_success
    saved = client.put(path, headers=admin_headers, json=personal)
    assert saved.status_code == 200, saved.text
    assert stored.count() == 1
    assert client.get(path, headers=admin_headers).json()["budget"] == 3


def test_admin_owned_challenge_runs_on_platform_key(client, provider, admin_headers, user_headers, make_user,
                                                    headers_for, db, monkeypatch, battle_worker):
    """Production before staff save funding limits: Studio gives each new
    evaluation a default credits plan. An admin's challenge still runs on the
    platform key, for the admin and the evaluators assigned to it; a
    non-admin's challenge needs the creator's own key."""
    from test_platform_assigned_reviewers import assigned_evaluation, members_path
    from models.funding import Allocation
    monkeypatch.setenv("STUDIO_FUNDING", "studio")
    evaluator = make_user(name="assigned-evaluator")
    owned = assigned_evaluation(client, admin_headers)
    assert db.query(Allocation).filter_by(source="credits").count() == 1
    added = client.post(members_path(owned), json={"username_or_email": evaluator.email}, headers=admin_headers)
    assert added.is_success, added.text
    for headers in (admin_headers, headers_for(evaluator)):
        start = client.post("/arena/battles", json={"arena_challenge_id": owned["arena_id"]}, headers=headers)
        assert start.status_code == 202, start.text
    battle_worker.drain()
    assert provider.calls and not db.query(Charge).count()

    theirs = publish(client, user_headers, draft(client, user_headers, methods=["human"]))
    refused = start_battle(client, user_headers, theirs["arena_id"])
    assert refused.status_code == 402, refused.text
    assert "personal API key" in refused.json()["detail"]
