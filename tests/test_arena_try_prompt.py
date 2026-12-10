"""Try prompt: an admin runs a draft Arena Prompt on one Arena Model with
sample text, before creating the Arena Challenge, and sees the output and
what it cost. Nothing is stored.

OpenRouter is the in-memory ``model_gateway``, scripted per model id.
"""

from decimal import Decimal

from sqlalchemy import func, select

from database import Base
from test_arena_model_pool import no_inference_provider_configured  # noqa: F401
from ports.model_gateway import GENERATION_SETTINGS, CompletionCall, Usage

PROMPT = "Translate the Tibetan text into English. Answer with the translation only."
TEXT = "བཀྲ་ཤིས་བདེ་ལེགས།"


def try_prompt(client, headers, model_id="openai/gpt-5", prompt=PROMPT, text=TEXT):
    return client.post(
        "/arena/challenges/try-prompt",
        json={"model_id": model_id, "prompt": prompt, "text": text},
        headers=headers,
    )


def test_admin_sees_the_models_output_and_usage(client, model_gateway, admin_headers):
    model_gateway.script(
        "openai/gpt-5",
        output="Greetings and good fortune.",
        usage=Usage(
            prompt_tokens=31,
            completion_tokens=7,
            cost_usd=Decimal("0.000109"),
            served_model="openai/gpt-5-2025-08-07",
            provider="OpenAI",
        ),
    )

    response = try_prompt(client, admin_headers)

    assert response.status_code == 200
    assert response.json() == {
        "output": "Greetings and good fortune.",
        "usage": {
            "prompt_tokens": 31,
            "completion_tokens": 7,
            "cost_usd": "0.000109",
            "served_model": "openai/gpt-5-2025-08-07",
            "provider": "OpenAI",
        },
    }


def test_any_openrouter_text_model_can_be_tried_even_in_no_arena_model_pool(client, db, model_gateway, admin_headers):
    """The Arena Challenge, and so its pool, does not exist yet while its
    Arena Prompt is being written."""
    from models import ArenaModel

    response = try_prompt(client, admin_headers, model_id="x-ai/grok-4")

    assert response.status_code == 200, response.text
    assert response.json()["output"] == f"x-ai/grok-4 translation of: {TEXT}"
    assert db.query(ArenaModel).count() == 0


def test_the_prompt_is_the_system_message_and_the_text_the_user_message_under_the_arena_settings(
    client, model_gateway, admin_headers
):
    try_prompt(client, admin_headers, model_id="anthropic/claude-sonnet-4.5", prompt=PROMPT, text=TEXT)

    assert model_gateway.calls == [
        CompletionCall(model_id="anthropic/claude-sonnet-4.5", system=PROMPT, user=TEXT, settings=GENERATION_SETTINGS)
    ]


def _row_counts(db):
    return {table.name: db.scalar(select(func.count()).select_from(table)) for table in Base.metadata.sorted_tables}


def test_trying_a_prompt_stores_nothing(client, db, model_gateway, admin_headers):
    before = _row_counts(db)

    assert try_prompt(client, admin_headers).status_code == 200

    db.expire_all()
    assert _row_counts(db) == before


def test_users_who_are_not_admins_are_refused_and_no_model_is_called(client, model_gateway, user_headers):
    response = try_prompt(client, user_headers)

    assert response.status_code == 403
    assert model_gateway.calls == []


def test_anonymous_callers_are_refused_and_no_model_is_called(client, model_gateway):
    response = try_prompt(client, headers={})

    assert response.status_code in (401, 403)
    assert model_gateway.calls == []


def test_try_prompt_answers_503_without_any_inference_provider_key(
    client, no_inference_provider_configured, admin_headers
):
    response = try_prompt(client, admin_headers)

    assert response.status_code == 503
    assert "no inference provider configured" in response.json()["detail"]


def test_a_failed_model_call_answers_502_with_the_reason(client, model_gateway, admin_headers):
    model_gateway.script("openai/gpt-5", fail="No endpoints found for openai/gpt-5")

    response = try_prompt(client, admin_headers)

    assert response.status_code == 502
    assert response.json()["detail"] == "The model call failed: No endpoints found for openai/gpt-5"


def test_a_model_that_does_not_answer_in_time_answers_504(client, model_gateway, admin_headers):
    model_gateway.script("openai/gpt-5", timeout=True)

    response = try_prompt(client, admin_headers)

    assert response.status_code == 504
    assert response.json()["detail"] == "The model did not answer within 120 seconds."


def test_an_empty_prompt_or_text_is_refused_before_any_model_is_called(client, model_gateway, admin_headers):
    assert try_prompt(client, admin_headers, prompt="").status_code == 422
    assert try_prompt(client, admin_headers, text="").status_code == 422
    assert model_gateway.calls == []
