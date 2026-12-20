"""The step-3 model assistant: ``POST /platform/model-assistant``.

The assistant model is scripted with the fake gateway's ``script_turns``.
Whatever it writes, the models in a reply come from the suggestion engine."""
import datetime
import json
from decimal import Decimal

import pytest

from ports.model_gateway import ModelGatewayError, ToolCall, Turn, Usage
from test_model_advisor import LISTED, model

ASSISTANT = "google/gemini-3-flash"


def usage(cost="0.002"):
    return Usage(prompt_tokens=100, completion_tokens=50, cost_usd=Decimal(cost), served_model=ASSISTANT, provider="Fake")


def calls(*named):
    """A turn that calls tools: ``("name", {arguments})`` pairs."""
    tool_calls = tuple(ToolCall(f"call-{n}", name, arguments if isinstance(arguments, str) else json.dumps(arguments))
                       for n, (name, arguments) in enumerate(named))
    return Turn("", tool_calls, usage(), {"role": "assistant", "tool_calls": len(tool_calls)})


def respond(text, choices=()):
    return calls(("respond", {"text": text, "choices": list(choices)}))


@pytest.fixture
def assistant(model_gateway, monkeypatch):
    monkeypatch.setenv("ARENA_ASSISTANT_MODEL", ASSISTANT)
    monkeypatch.setenv("ARENA_ASSISTANT_DAILY_MESSAGES", "3")
    monkeypatch.delenv("ARENA_ASSISTANT_MONTHLY_USD", raising=False)
    model_gateway.models = list(LISTED)
    return model_gateway


def say(client, headers, *texts, status=200, methods=("ai",), locale="en", suggest=None, **context):
    messages = [{"role": "user" if n % 2 == 0 else "assistant", "text": text} for n, text in enumerate(texts)]
    body = dict(locale=locale, messages=messages, context=dict(
        task="question_answer", input_language="en", output_language="en", methods=list(methods), **context))
    if suggest is not None:
        body["suggest"] = suggest
    response = client.post("/platform/model-assistant", headers=headers, json=body)
    assert response.status_code == status, response.text
    return response.json()


def test_a_question_comes_back_with_choices_and_no_models(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT, respond("Where do these questions come from?", ["A monastic college exam", "Skip"]))
    result = say(client, user_headers, "Help me choose models")
    assert result == {"reply": "Where do these questions come from?", "choices": ["A monastic college exam", "Skip"],
                      "suggestion": None, "source_details": None}
    call = assistant.turn_calls[0]
    assert call.model_id == ASSISTANT and call.messages[0]["role"] == "system"
    assert "judge" in call.messages[0]["content"] and "Reply in English" in call.messages[0]["content"]
    assert [m["role"] for m in call.messages[1:]] == ["user"]
    assert {tool.name for tool in call.tools} == {"suggest_models", "explain", "save_source_details", "respond"}


def test_source_details_are_saved_for_step_4_and_used_for_matching(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT,
        calls(("save_source_details", {"tradition": "Geluk", "college": "Sera Je", "subject": "Madhyamaka", "evil": 1})),
        respond("Thanks. What matters most?", ["Strongest models", "Low cost"]))
    result = say(client, user_headers, "Help", "Where from?", "A Geluk Madhyamaka exam at Sera Je")
    assert result["source_details"] == {"tradition": "Geluk", "college": "Sera Je", "subject": "Madhyamaka"}
    assert result["suggestion"] is None


def test_models_come_only_from_the_engine_whatever_the_model_writes(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT,
        calls(("suggest_models", {"goal": "best", "count": 4, "include_ids": ["made-up/model-9000"]})),
        respond("I suggest made-up/model-9000 and openai/gpt-5.", ["Cheaper", "Why these?"]))
    result = say(client, user_headers, "Strongest models please")
    suggestion = result["suggestion"]
    listed = {m.id for m in LISTED}
    assert len(suggestion["contestants"]) == 4 and {i["model_id"] for i in suggestion["contestants"]} <= listed
    assert len(suggestion["judges"]) == 3 and {i["model_id"] for i in suggestion["judges"]} <= listed
    assert "made-up/model-9000" not in json.dumps(suggestion)
    # The model saw the engine's result as a tool result.
    tool_message = assistant.turn_calls[1].messages[-1]
    assert tool_message["role"] == "tool" and "contestants" in tool_message["content"]


def test_human_grading_gets_no_judges(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT, calls(("suggest_models", {})), respond("Here you are."))
    result = say(client, user_headers, "Suggest", methods=["human"])
    assert result["suggestion"]["contestants"] and result["suggestion"]["judges"] == []
    assert "judge" not in assistant.turn_calls[0].messages[0]["content"]


def test_explain_reads_one_offered_model_and_refuses_others(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT,
        calls(("explain", {"model_id": "openai/gpt-5"}), ("explain", {"model_id": "nope/x"}), ("bad", "{")),
        respond("GPT-5 has no results here yet."))
    say(client, user_headers, "Why GPT-5?")
    results = [json.loads(m["content"]) for m in assistant.turn_calls[1].messages if m["role"] == "tool"]
    assert results[0]["id"] == "openai/gpt-5" and results[0]["evidence"] is None
    assert "error" in results[1] and "error" in results[2]


def test_tool_calls_are_capped_then_the_model_must_answer(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT, *[calls(("explain", {"model_id": "openai/gpt-5"}))] * 4,
                           Turn("Plain answer.", (), usage(), {"role": "assistant", "content": "Plain answer."}))
    result = say(client, user_headers, "Tell me everything")
    assert result["reply"] == "Plain answer." and result["choices"] == []
    assert [call.may_call_tools for call in assistant.turn_calls] == [True, True, True, True, False]


def test_replies_follow_the_ui_language(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT, respond("འདྲི་བ་འདི་དག་གང་ནས་ཡིན།"))
    say(client, user_headers, "Help", locale="bo")
    assert "Reply in Tibetan" in assistant.turn_calls[0].messages[0]["content"]


def test_daily_cap_counts_messages_and_spend_but_admins_are_exempt(client, user_headers, admin_headers, assistant, db):
    from models.platform import ModelAssistantUsage
    for _ in range(3):
        assistant.script_turns(ASSISTANT, respond("Ok."))
        say(client, user_headers, "Hi")
    refused = say(client, user_headers, "Hi", status=429)
    assert "today" in refused["detail"]
    row = db.query(ModelAssistantUsage).filter(ModelAssistantUsage.user_id != None).first()  # noqa: E711
    assert row.messages == 3 and row.cost_usd == Decimal("0.006")
    for _ in range(4):
        assistant.script_turns(ASSISTANT, respond("Ok."))
        say(client, admin_headers, "Hi")


def test_monthly_platform_limit_refuses_everyone(client, user_headers, admin_headers, assistant, monkeypatch):
    monkeypatch.setenv("ARENA_ASSISTANT_MONTHLY_USD", "0.002")
    assistant.script_turns(ASSISTANT, respond("Ok."))
    say(client, admin_headers, "Hi")
    assert "month" in say(client, user_headers, "Hi", status=429)["detail"]


def test_gateway_failure_or_missing_model_is_502_and_still_counts_its_spend(client, user_headers, assistant, db):
    from models.platform import ModelAssistantUsage
    assistant.script_turns(ASSISTANT, calls(("explain", {"model_id": "openai/gpt-5"})), ModelGatewayError("down"))
    assert "Choose models yourself" in say(client, user_headers, "Hi", status=502)["detail"]
    assert db.query(ModelAssistantUsage).one().cost_usd == Decimal("0.002")
    assistant.models = [m for m in LISTED if m.id != ASSISTANT]
    say(client, user_headers, "Hi", status=502)


def test_a_transcript_must_end_with_the_user_and_stay_small(client, user_headers, assistant):
    say(client, user_headers, "Hi", "Hello", status=422)
    say(client, user_headers, *(["x" * 2000] * 9), status=422)
    say(client, user_headers, *(["Hi"] * 21), status=422)


def test_the_forms_goal_step_suggests_before_the_model_speaks(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT, respond("These models have results in Tibetan.", ["Cheaper"]))
    result = say(client, user_headers, "Geluk · Sera Je", "What matters most?", "Low cost · $5",
                 suggest={"goal": "cheap", "budget_usd": 5},
                 source_details={"tradition": "Geluk", "college": "Sera Je"})
    assert result["reply"] == "These models have results in Tibetan." and result["choices"] == ["Cheaper"]
    assert result["suggestion"]["contestants"] and len(result["suggestion"]["judges"]) == 3
    system = assistant.turn_calls[0].messages[0]["content"]
    assert result["suggestion"]["contestants"][0]["model_id"] in system
    assert "Do not ask where the questions come from, and do not ask about a budget" in system
    # Only one model call: the suggestion needed none.
    assert len(assistant.turn_calls) == 1


def test_a_suggestion_from_the_goal_step_survives_a_failing_model(client, user_headers, assistant):
    assistant.script_turns(ASSISTANT, ModelGatewayError("down"))
    result = say(client, user_headers, "Strongest models", suggest={"goal": "best"}, methods=["human"])
    assert result["reply"] == "" and result["choices"] == []
    assert result["suggestion"]["contestants"] and result["suggestion"]["judges"] == []
