"""Battles whose models run the skill's scripts: an admin creates an Arena
Challenge from a skill with ``scripts_enabled``, and the Battle generation
worker gives each model a ``run_script`` tool, runs what it calls in the
sandbox and gives the output back until the model answers.

GitHub, OpenRouter, the object storage and the script runner are the
in-memory fakes.
"""

import json
import threading
from decimal import Decimal

import pytest

from ports.model_gateway import (
    GENERATION_SETTINGS,
    Completion,
    InMemoryModelGateway,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayNoVisibleAnswer,
    ModelGatewayTimeout,
    ToolCall,
    Turn,
    Usage,
)
from ports.sandbox import InMemorySandbox, SandboxError, SandboxNotConfigured, ScriptRun
from service import script_tool
from test_arena_challenges import arena_challenge_fields, listed, openrouter_model
from test_arena_skill_import import EXPECTED_PROMPT, LINK, SHA, SKILL, create_from, github, preview  # noqa: F401
from test_battle_start import TEXT, read_battle, start_battle

GPT = "openai/gpt-5"
CLAUDE = "anthropic/claude-sonnet-4.5"
WITHOUT_TOOLS = "someone/no-tools"
SCRIPT = "scripts/segment.py"


def usage(prompt=10, completion=5, cost="0.01"):
    return Usage(prompt, completion, Decimal(cost), "served-model", "Fake")


def calls(*arguments, name=script_tool.RUN_SCRIPT, text=""):
    """A turn that calls ``run_script`` once for each of ``arguments``."""
    tool_calls = tuple(
        ToolCall(f"call-{n}", name, value if isinstance(value, str) else json.dumps(value))
        for n, value in enumerate(arguments)
    )
    return Turn(text, tool_calls, usage(), {"role": "assistant", "calls": len(tool_calls)})


def says(output):
    return Turn(output, (), usage(), {"role": "assistant", "content": output})


def segment(text="ka kha"):
    return {"path": SCRIPT, "input": text}


@pytest.fixture
def models(model_gateway):
    """OpenRouter, listing two models that can call tools and one that cannot."""
    from dataclasses import replace

    model_gateway.models = [
        replace(openrouter_model(GPT), supports_tools=True),
        replace(openrouter_model(CLAUDE), supports_tools=True),
        openrouter_model(WITHOUT_TOOLS),
    ]
    return model_gateway


def create(client, headers, **overrides):
    pin = preview(client, headers).json()["pin"]
    return create_from(client, headers, pin, **{"scripts_enabled": True, **overrides})


@pytest.fixture
def scripted(client, admin_headers, models, github):  # noqa: F811
    """An Arena Challenge whose models may run ``SCRIPT``."""
    response = create(client, admin_headers)
    assert response.status_code == 201, response.text
    return response.json()


def battle(client, headers, admin_headers, worker, arena_challenge):
    """Start and generate a Battle; as an admin sees it, with each side's
    output, script runs and usage by model id under ``sides``."""
    started = start_battle(client, headers, arena_challenge["id"])
    assert started.status_code == 202, started.text
    worker.drain()
    result = read_battle(client, admin_headers, started.json()["id"])
    result["sides"] = {
        result[f"model_{side}"]["id"]: {
            "output": result[f"output_{side}"],
            "runs": result[f"script_runs_{side}"],
            "usage": result[f"usage_{side}"],
        }
        for side in ("a", "b")
    }
    return result


# Creating


def test_the_preview_names_the_scripts_models_could_run(client, admin_headers, github):  # noqa: F811
    assert preview(client, admin_headers).json()["runnable_scripts"] == [SCRIPT]


def test_scripts_are_off_unless_asked_for(client, admin_headers, models, github):  # noqa: F811
    response = create(client, admin_headers, scripts_enabled=False)

    assert response.status_code == 201, response.text
    assert response.json()["scripts_enabled"] is False


def test_creating_with_scripts_is_shown_to_everyone_and_cannot_be_changed(client, admin_headers, scripted):
    assert scripted["scripts_enabled"] is True
    assert listed(client)[scripted["id"]]["scripts_enabled"] is True

    changed = client.patch(
        f"/arena/challenges/{scripted['id']}", json={"name": "x", "scripts_enabled": False}, headers=admin_headers
    )
    assert changed.status_code == 422


def test_a_written_prompt_has_no_scripts_to_run(client, admin_headers, models):
    response = client.post(
        "/arena/challenges", json=arena_challenge_fields(scripts_enabled=True), headers=admin_headers
    )

    assert response.status_code == 422
    assert "Only an imported skill has scripts" in response.text


@pytest.mark.parametrize("files", [{}, {"scripts/run.ts": "console.log(1)"}])
def test_a_skill_without_a_script_that_can_run_is_refused(
    client, admin_headers, models, skill_source, storage, files
):
    skill_source.add_repo("BuddhistAI", "skills", {"skills/translator/SKILL.md": "Translate.", **{
        f"skills/translator/{path}": text for path, text in files.items()
    }}, sha=SHA)

    response = create(client, admin_headers)

    assert response.status_code == 400
    assert "no script models can run" in response.json()["detail"]
    assert listed(client) == {} and storage.objects == {}


def test_a_starting_model_that_cannot_call_tools_is_refused(client, admin_headers, models, github, storage):  # noqa: F811
    response = create(client, admin_headers, model_ids=[GPT, WITHOUT_TOOLS])

    assert response.status_code == 400
    assert WITHOUT_TOOLS in response.json()["detail"] and GPT not in response.json()["detail"]
    assert listed(client) == {} and storage.objects == {}


def test_without_a_script_runner_it_answers_503(app, client, admin_headers, models, github):  # noqa: F811
    from ports.sandbox import get_sandbox_lazily

    def not_configured():
        raise SandboxNotConfigured("CLOUDFLARE_RUNNER_URL not set")

    app.dependency_overrides[get_sandbox_lazily] = lambda: not_configured

    response = create(client, admin_headers)

    assert response.status_code == 503
    assert "CLOUDFLARE_RUNNER_URL" in response.json()["detail"]
    assert create(client, admin_headers, scripts_enabled=False).status_code == 201


def test_only_models_that_can_call_tools_are_offered_to_and_join_its_pool(client, admin_headers, scripted):
    url = f"/arena/challenges/{scripted['id']}/models"

    offered = client.get(f"{url}/openrouter", headers=admin_headers).json()["models"]
    added = client.post(url, json={"id": WITHOUT_TOOLS}, headers=admin_headers)

    assert {model["id"] for model in offered} == {GPT, CLAUDE}
    assert added.status_code == 400
    assert "cannot call tools" in added.json()["detail"]


def test_the_model_list_says_which_models_can_call_tools(client, admin_headers, models):
    listing = client.get("/arena/models/openrouter", headers=admin_headers).json()["models"]

    assert {model["id"]: model["supports_tools"] for model in listing} == {
        GPT: True, CLAUDE: True, WITHOUT_TOOLS: False,
    }


# Battles


def test_a_model_runs_a_script_and_answers_with_what_it_printed(
    client, user_headers, admin_headers, scripted, models, sandbox, battle_worker
):
    models.script_turns(GPT, calls(segment("ka kha"), text="Let me check."), says("The answer."))
    models.script_turns(CLAUDE, says("Without scripts."))
    sandbox.script(SCRIPT, ScriptRun("ka|kha\n", "", 0, seconds=1.5))

    result = battle(client, user_headers, admin_headers, battle_worker, scripted)

    assert result["status"] == "ready"
    assert result["sides"][CLAUDE]["output"] == "Without scripts."
    assert result["sides"][CLAUDE]["runs"] == []
    side = result["sides"][GPT]
    assert side["output"] == "The answer."
    assert side["runs"] == [
        {
            "script": SCRIPT, "input": "ka kha", "stdout": "ka|kha\n", "stderr": "", "exit_code": 0,
            "timed_out": False, "truncated": False, "seconds": 1.5, "refused": None,
        }
    ]
    # Both turns are paid for.
    assert (side["usage"]["prompt_tokens"], side["usage"]["completion_tokens"]) == (20, 10)
    assert Decimal(side["usage"]["cost_usd"]) == Decimal("0.02")

    first, second = [call for call in models.turn_calls if call.model_id == GPT]
    assert [message["content"] for message in first.messages] == [EXPECTED_PROMPT, TEXT]
    assert first.settings == GENERATION_SETTINGS
    [tool] = first.tools
    assert tool.name == "run_script"
    assert tool.parameters["properties"]["path"]["enum"] == [SCRIPT]
    assert second.messages[2] == {"role": "assistant", "calls": 1}
    assert second.messages[3]["tool_call_id"] == "call-0"
    assert json.loads(second.messages[3]["content"]) == {"exit_code": 0, "stdout": "ka|kha\n", "stderr": ""}


def test_the_scripts_come_from_the_snapshot_not_from_github(
    client, user_headers, admin_headers, scripted, models, sandbox, battle_worker, skill_source
):
    skill_source.repos.clear()
    models.script_turns(GPT, calls(segment()), says("Done."))

    assert battle(client, user_headers, admin_headers, battle_worker, scripted)["status"] == "ready"

    [run] = sandbox.calls
    # What was imported: not the skipped files, and not the repo's others.
    assert run.files == {
        path.removeprefix("skills/translator/"): SKILL[path].encode()
        for path in (f"skills/translator/{name}" for name in ("SKILL.md", "reference/glossary.md", SCRIPT))
    }
    assert (run.script, run.input_text) == (SCRIPT, "ka kha")


def test_models_get_no_tool_where_scripts_are_off(
    client, user_headers, admin_headers, models, github, sandbox, battle_worker  # noqa: F811
):
    challenge = create(client, admin_headers, scripts_enabled=False).json()

    result = battle(client, user_headers, admin_headers, battle_worker, challenge)

    assert result["status"] == "ready"
    assert models.turn_calls == [] and sandbox.calls == []
    assert result["script_runs_a"] is None and result["script_runs_b"] is None


def test_the_starter_sees_the_runs_with_the_outputs_but_not_the_models(
    client, user_headers, scripted, models, battle_worker
):
    for model in (GPT, CLAUDE):
        models.script_turns(model, calls(segment()), says("Done."))
    battle_id = start_battle(client, user_headers, scripted["id"]).json()["id"]
    assert read_battle(client, user_headers, battle_id)["script_runs_a"] is None

    battle_worker.drain()

    ready = read_battle(client, user_headers, battle_id)
    assert [run["stdout"] for run in ready["script_runs_a"] + ready["script_runs_b"]] == ["KA KHA", "KA KHA"]
    assert ready["model_a"] is None and ready["model_b"] is None


def test_a_script_runner_that_is_down_fails_the_battle_and_keeps_the_runs_before(
    client, user_headers, admin_headers, scripted, models, sandbox, battle_worker
):
    models.script_turns(GPT, calls({"path": "nope.py", "input": ""}), calls(segment()), says("Never reached."))
    models.script_turns(CLAUDE, says("Fine."))
    sandbox.script(SCRIPT, SandboxError("The script runner answered 502"))

    result = battle(client, user_headers, admin_headers, battle_worker, scripted)

    assert result["status"] == "failed"
    assert f"{GPT}: The script runner answered 502" in result["error_message"]
    assert [run["script"] for run in result["sides"][GPT]["runs"]] == ["nope.py"]


def test_a_missing_snapshot_fails_the_battle(
    client, user_headers, admin_headers, scripted, storage, battle_worker
):
    storage.objects.clear()

    assert battle(client, user_headers, admin_headers, battle_worker, scripted)["status"] == "failed"


# The tool loop


FILES = {"SKILL.md": b"Translate.", SCRIPT: b"print(1)", "notes.ts": b""}


def ask(*turns, sandbox=None, cancel=None, **options):
    """``script_tool.answer`` from a model that answers with ``turns``.
    Returns its completion, the runs and the gateway."""
    gateway = InMemoryModelGateway()
    gateway.script_turns(GPT, *turns)
    runs = []
    completion = script_tool.answer(
        gateway, sandbox or InMemorySandbox(), FILES, GPT, "Translate.", TEXT, GENERATION_SETTINGS,
        cancel or threading.Event(), runs, **options,
    )
    return completion, runs, gateway


def results(gateway):
    """What the model got back for its calls, as of its last turn."""
    return [json.loads(m["content"]) for m in gateway.turn_calls[-1].messages if m["role"] == "tool"]


@pytest.mark.parametrize(
    "turn, reason",
    [
        (calls({"path": "/etc/passwd", "input": ""}), "'path' must be one of: scripts/segment.py."),
        (calls({"path": "notes.ts", "input": ""}), "'path' must be one of"),
        (calls({"path": ["x"], "input": ""}), "'path' must be one of"),
        (calls({"path": SCRIPT, "input": 3}), "'input' must be a string."),
        (calls({"path": SCRIPT, "input": "x" * 200_001}), "at most 200000 characters"),
        (calls('{"path": "scripts/seg'), "not a JSON object"),
        (calls("[1]"), "not a JSON object"),
        (calls(segment(), name="delete_everything"), "there is no tool 'delete_everything'"),
    ],
)
def test_a_call_that_makes_no_sense_is_not_run_and_the_model_is_told_why(turn, reason):
    sandbox = InMemorySandbox()

    completion, runs, gateway = ask(turn, says("Done."), sandbox=sandbox)

    assert completion.output == "Done."
    assert sandbox.calls == []
    assert reason in runs[0]["refused"]
    assert reason in results(gateway)[0]["error"]


def test_the_model_is_told_when_a_script_crashes_is_stopped_or_prints_too_much():
    for outcome, note in [
        (ScriptRun("", "Traceback", 1), None),
        (ScriptRun("", "", 124, timed_out=True), "ran too long"),
        (ScriptRun("xxx", "", 0, truncated=True), "was cut"),
    ]:
        sandbox = InMemorySandbox()
        sandbox.script(SCRIPT, outcome)

        _, _, gateway = ask(calls(segment()), says("Done."), sandbox=sandbox)

        [result] = results(gateway)
        assert (result["exit_code"], result["stderr"]) == (outcome.exit_code, outcome.stderr)
        assert (note or "") in result.get("note", "")


def test_each_side_gets_five_calls_and_then_must_answer():
    sandbox = InMemorySandbox()

    completion, runs, gateway = ask(
        calls(segment("1"), segment("2"), segment("3")),
        calls(segment("4"), segment("5"), segment("6")),
        says("Done."),
        sandbox=sandbox,
    )

    assert completion.output == "Done."
    assert [call.input_text for call in sandbox.calls] == ["1", "2", "3", "4", "5"]
    assert len(runs) == 5
    # Every call gets a result, or the provider refuses the next turn.
    assert len(results(gateway)) == 6
    assert "all 5 calls" in results(gateway)[-1]["error"]
    assert [call.may_call_tools for call in gateway.turn_calls] == [True, True, False]


def test_a_model_that_will_not_stop_calling_fails():
    with pytest.raises(ModelGatewayError, match="went on calling scripts"):
        ask(*[calls(segment()) for _ in range(6)])


def test_an_empty_answer_after_a_script_carries_the_whole_usage():
    with pytest.raises(ModelGatewayNoVisibleAnswer) as caught:
        ask(calls(segment()), ModelGatewayNoVisibleAnswer(Completion("", usage())))

    assert caught.value.completion.usage.prompt_tokens == 20


def test_no_script_runs_once_the_other_side_has_failed():
    cancel, sandbox = threading.Event(), InMemorySandbox()
    cancel.set()

    with pytest.raises(ModelGatewayCancelled):
        ask(calls(segment()), sandbox=sandbox, cancel=cancel)
    assert sandbox.calls == []


def test_a_side_that_takes_too_long_in_all_times_out():
    times = iter([0, 1, script_tool.TIME_LIMIT_SECONDS + 1])

    with pytest.raises(ModelGatewayTimeout):
        ask(calls(segment()), says("Too late."), now=lambda: next(times))


def test_input_that_is_not_valid_unicode_is_repaired():
    _, runs, _ = ask(calls('{"path": "scripts/segment.py", "input": "ka\\ud800"}'), says("Done."))

    assert runs[0]["input"] == "ka?"
    assert runs[0]["stdout"] == "KA?"
