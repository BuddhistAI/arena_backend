"""Studio comparisons whose models run their own skill's scripts
(``scripts-v1``): each side gets a ``run_script`` tool for its own package
only, within what its answer may cost."""

import json
from dataclasses import replace
from decimal import Decimal

import pytest

from models.funding import Charge
from ports.model_gateway import GENERATION_SETTINGS
from ports.sandbox import SandboxError, ScriptRun
from service import funding, script_tool
from test_battle_skill_scripts import calls, says
from test_battle_start import read_battle, start_battle
from test_battle_vote import vote
from test_configurations import card, upload
from test_platform import MODELS, draft, provider, publish  # noqa: F401

SCRIPT = "scripts/check.py"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_RUNNER_URL", "https://runner.test/run")
    monkeypatch.setenv("CLOUDFLARE_RUNNER_TOKEN", "test-token")


@pytest.fixture
def tools(provider):  # noqa: F811
    provider.models = [replace(model, supports_tools=True) for model in provider.models]
    return provider


def skill(client, headers, version):
    response = upload(client, headers, **{"memory.md": f"Memory {version}", SCRIPT: f"print({version})"})
    assert response.status_code == 201, response.text
    return response.json()


def scripted(package, model=MODELS[0], **changes):
    return {**card(package["id"], model), "name": f"With scripts {package['id'][:4]}", "harness": "scripts-v1", **changes}


def study(client, headers, *cards):
    return publish(client, headers, draft(client, headers, methods=["human"], configurations=list(cards)))


def generated(client, headers, worker, arena_id):
    started = start_battle(client, headers, arena_id)
    assert started.status_code == 202, started.text
    worker.drain()
    return started.json()["id"]


def test_each_version_runs_only_its_own_script(
    client, runner, tools, admin_headers, user_headers, battle_worker, sandbox
):
    one, two = skill(client, admin_headers, 1), skill(client, admin_headers, 2)
    live = study(client, admin_headers, scripted(one, MODELS[0]), scripted(two, MODELS[1]))
    for model in MODELS[:2]:
        tools.script_turns(model, calls({"path": SCRIPT, "input": model}), says(f"Answer of {model}"))

    battle_id = generated(client, user_headers, battle_worker, live["arena_id"])

    assert {call.input_text: call.files[SCRIPT] for call in sandbox.calls} == {
        MODELS[0]: b"print(1)", MODELS[1]: b"print(2)"}
    first = {call.model_id: call for call in tools.turn_calls if len(call.messages) == 2}
    for model, own, other in ((MODELS[0], "Memory 1", "Memory 2"), (MODELS[1], "Memory 2", "Memory 1")):
        system, user = (message["content"] for message in first[model].messages)
        assert own in user and other not in user and "Memory" not in system
        assert "print(" not in user

    # Which scripts ran would tell the two apart, so voters never see it.
    blind = read_battle(client, user_headers, battle_id)
    assert blind["status"] == "ready", blind
    assert {blind["output_a"], blind["output_b"]} == {f"Answer of {model}" for model in MODELS[:2]}
    assert blind["script_runs_a"] is blind["script_runs_b"] is blind["model_a"] is None
    seen = read_battle(client, admin_headers, battle_id)
    assert seen["script_runs_a"][0]["stdout"] == seen["script_runs_a"][0]["input"].upper()

    revealed = vote(client, user_headers, battle_id, "a").json()
    assert revealed["model_a"]["configuration"]["script_calls"] == 1
    assert revealed["model_a"]["configuration"]["harness"] == "scripts-v1"
    assert revealed["script_runs_a"] is None


def test_the_raw_model_beside_it_gets_no_tool(client, runner, tools, admin_headers, user_headers, battle_worker, sandbox):
    package = skill(client, admin_headers, 1)
    live = study(client, admin_headers, card(), scripted(package))
    tools.script_turns(MODELS[0], says("Checked"))
    battle_id = generated(client, user_headers, battle_worker, live["arena_id"])
    battle = read_battle(client, admin_headers, battle_id)
    assert battle["status"] == "ready"
    assert len(tools.calls) == len(tools.turn_calls) == 1 and not sandbox.calls
    # A model may answer without running anything; the record says so.
    sides = {battle[f"model_{s}"]["configuration"]["harness"]: s for s in "ab"}
    assert battle[f"script_runs_{sides['scripts-v1']}"] == []
    assert "script_calls" not in battle[f"model_{sides['direct-v1']}"]["configuration"]


def test_a_sandbox_outage_fails_the_battle(client, runner, tools, admin_headers, battle_worker, sandbox):
    live = study(client, admin_headers, card(), scripted(skill(client, admin_headers, 1)))
    tools.script_turns(MODELS[0], calls({"path": SCRIPT, "input": "x"}))
    sandbox.script(SCRIPT, SandboxError("The script runner answered 502"))
    battle = read_battle(client, admin_headers, generated(client, admin_headers, battle_worker, live["arena_id"]))
    assert battle["status"] == "failed" and "502" in battle["error_message"]


def test_who_may_use_scripts(client, runner, tools, admin_headers, user_headers, monkeypatch):
    assert client.get("/platform/harnesses", headers=admin_headers).json() == ["direct-v1", "scripts-v1"]
    assert client.get("/platform/harnesses", headers=user_headers).json() == ["direct-v1"]

    def save(headers, *cards):
        row = draft(client, headers, methods=["human"])
        return client.patch(f"/platform/evaluations/{row['id']}", headers=headers, json={"configurations": list(cards)})

    assert save(user_headers, card(), scripted(skill(client, user_headers, 1))).status_code == 403
    package = skill(client, admin_headers, 1)
    assert save(admin_headers, card(), scripted(package)).status_code == 200
    text_only = upload(client, admin_headers).json()
    assert save(admin_headers, card(), scripted(text_only)).status_code == 422
    typescript = upload(client, admin_headers, **{"scripts/check.ts": "1"}).json()
    assert save(admin_headers, card(), scripted(typescript)).status_code == 422
    monkeypatch.setenv("CLOUDFLARE_RUNNER_URL", "")
    assert save(admin_headers, card(), scripted(package)).status_code == 503
    assert client.get("/platform/harnesses", headers=admin_headers).json() == ["direct-v1"]


def test_only_models_with_a_script_need_tools(client, runner, tools, admin_headers):
    tools.models = [replace(model, supports_tools=model.id != MODELS[1]) for model in tools.models]
    package = skill(client, admin_headers, 1)
    study(client, admin_headers, card(model=MODELS[1]), scripted(package))
    row = draft(client, admin_headers, methods=["human"], configurations=[card(), scripted(package, MODELS[1])])
    refused = client.post(f"/platform/evaluations/{row['id']}/publish", headers=admin_headers)
    assert refused.status_code == 422 and MODELS[1] in refused.json()["detail"]


@pytest.fixture
def paid(client, runner, tools, admin_headers, monkeypatch, make_user, db):
    from cryptography.fernet import Fernet
    monkeypatch.setenv("STUDIO_KEY_ENCRYPTION", Fernet.generate_key().decode())
    monkeypatch.setattr("routers.funding.check_key", lambda key: {"valid": True})
    # As in production: the pinned gateway, over a fake OpenRouter.
    monkeypatch.setattr(funding, "gateway", lambda key: tools)
    limits = dict(allowance=5, models=MODELS, daily=10, monthly_usd=10, evaluation_usd=5,
                  user_usd=8, input_price=1, output_price=5)
    assert client.put("/platform/funding/admin", headers=admin_headers, json=limits).is_success
    assert client.post("/platform/funding/key/save?platform=true", headers=admin_headers,
                       json={"key": "test-provider-secret-key"}).is_success
    made = study(client, admin_headers, card(), scripted(skill(client, admin_headers, 1)))
    # An admin's own challenge runs unmetered on the platform key; metering
    # applies once a non-admin owns it.
    from models import Evaluation
    import uuid
    db.get(Evaluation, uuid.UUID(made["id"])).owner_id = make_user(name="paying-owner").id
    db.commit()
    return made


def test_every_call_of_a_funded_answer_is_reserved_and_settled(
    client, paid, tools, admin_headers, battle_worker, sandbox, db
):
    started = start_battle(client, admin_headers, paid["arena_id"])
    assert started.status_code == 202, started.text
    # A direct answer is reserved twice: it is asked again after no visible answer.
    one_call = 2 * (funding.INPUT_LIMIT * 1 + 4096 * 5) / Decimal(1000000)
    with_scripts = (2 * funding.INPUT_LIMIT * 1 + 6 * 4096 * 5) / Decimal(1000000)
    assert db.query(Charge).one().reserved == one_call + with_scripts
    tools.script_turns(MODELS[0], calls({"path": SCRIPT, "input": "draft"}), says("Checked"))
    battle_worker.drain()
    db.expire_all()
    charge = db.query(Charge).one()
    battle = read_battle(client, admin_headers, started.json()["id"])
    assert battle["status"] == "ready" and len(sandbox.calls) == 1
    # Both turns are charged: 0.01 each, besides the other side's call.
    cost = sum(Decimal(str(battle[f"usage_{side}"]["cost_usd"])) for side in "ab")
    assert charge.state == "settled" and charge.amount == cost >= Decimal("0.02")
    assert all(call.settings.max_prompt_price for call in tools.turn_calls)


def answer(gateway, sandbox, budget, user="text", max_tokens=256):
    import threading
    return script_tool.answer(
        gateway, sandbox, {SCRIPT: b""}, MODELS[0], "system", user,
        replace(GENERATION_SETTINGS, max_tokens=max_tokens), threading.Event(), [],
        budget=script_tool.InputBudget(budget))


def test_a_long_output_is_cut_to_what_the_answer_may_still_read(model_gateway, sandbox):
    sandbox.script(SCRIPT, ScriptRun("བོད་\n\"" * 20_000, "", 0))
    two = calls({"path": SCRIPT, "input": "1"}, {"path": SCRIPT, "input": "2"})
    model_gateway.script_turns(MODELS[0], two, says("Done"))
    assert answer(model_gateway, sandbox, 30_000).output == "Done"
    results = [json.loads(m["content"]) for m in model_gateway.turn_calls[-1].messages if m["role"] == "tool"]
    assert len(results) == 2 and all(r["stdout"] and "cut" in r["note"] for r in results)
    assert len(json.dumps(model_gateway.turn_calls[-1].messages, ensure_ascii=False).encode()) < 30_000


def test_the_model_must_answer_when_no_room_is_left_for_another_call(model_gateway, sandbox):
    model_gateway.script_turns(MODELS[0], says("Done"))
    assert answer(model_gateway, sandbox, 30_000, user="x" * 25_000).output == "Done"
    assert model_gateway.turn_calls[0].may_call_tools is False


def test_an_answer_never_reads_more_than_its_budget(model_gateway, sandbox):
    """Even a model that calls a script whenever it may."""
    turn = calls({"path": SCRIPT, "input": "x" * 3000})
    read = []

    class Greedy:
        def complete_turn(self, model_id, messages, settings, tools, may_call_tools=True, cancel=None):
            size = len(json.dumps(list(messages), ensure_ascii=False).encode())
            read.append(size)
            reply = turn if may_call_tools else says("Done")
            return replace(reply, usage=replace(reply.usage, prompt_tokens=size))

    assert answer(Greedy(), sandbox, 30_000, user="x" * 9000).output == "Done"
    assert len(read) > 1 and max(read) <= 30_000 and sum(read) <= 2 * 30_000
