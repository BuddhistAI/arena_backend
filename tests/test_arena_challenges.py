"""Arena Challenges: one is created for a language pair with its Arena Prompt
and at least two starting Arena Models, and it is Live at once with those
models as its Arena Model Pool. Anyone can list the Live and Closed Arena
Challenges.

OpenRouter is the in-memory ``model_gateway``.
"""

import datetime
from decimal import Decimal
import pytest
from ports.model_gateway import GatewayModel
from arena_setup import Answer, GPT, PROMPT, create_arena_challenge, listed, openrouter, pool_of  # noqa: F401

"""The Arena Models (id: OpenRouter name) a new Arena Challenge starts with,
unless a test says otherwise."""


def test_admin_creates_a_live_arena_challenge_with_its_prompt_languages_and_creator(
    client, openrouter, make_user, headers_for, clock
):
    admin = make_user("admin")
    clock.set(datetime.datetime(2026, 12, 8, 9, 30))

    response = create_arena_challenge(client, headers_for(admin))

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["name"] == "Tibetan to English"
    assert created["type"] == "translation"
    assert created["source_language"] == "bo"
    assert created["target_language"] == "en"
    assert created["prompt"] == PROMPT
    assert created["status"] == "live"
    assert created["created_by"] == admin.id
    assert created["created_at"] == "2026-12-08T09:30:00"
    assert created["closed_at"] is None
    assert listed(client)[created["id"]] == created


def test_a_new_arena_challenge_has_its_starting_models_as_its_pool(
    client, openrouter, make_user, headers_for, clock
):
    admin = make_user("admin")
    clock.set(datetime.datetime(2026, 12, 8, 9, 30))

    created = create_arena_challenge(client, headers_for(admin)).json()

    assert pool_of(client, headers_for(admin), created["id"]) == {
        "anthropic/claude-sonnet-4.5": {
            "id": "anthropic/claude-sonnet-4.5",
            "display_name": "Anthropic: Claude Sonnet 4.5",
            "added_by": admin.id,
            "added_at": "2026-12-08T09:30:00",
        },
        "openai/gpt-5": {
            "id": "openai/gpt-5",
            "display_name": "OpenAI: GPT-5",
            "added_by": admin.id,
            "added_at": "2026-12-08T09:30:00",
        },
    }


def test_admin_creates_a_question_answer_arena_challenge_in_one_language(client, openrouter, admin_headers):
    response = create_arena_challenge(
        client,
        admin_headers,
        name="Tibetan Q&A",
        type="question_answer",
        source_language="bo",
        target_language="bo",
        prompt="Answer the question in Tibetan.",
    )

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["type"] == "question_answer"
    assert (created["source_language"], created["target_language"]) == ("bo", "bo")
    assert listed(client)[created["id"]] == created


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/arena/challenge"),
        ("post", "/arena/challenge"),
        ("get", "/arena/template"),
        ("get", "/arena/category"),
        ("get", "/arena/ranking"),
        ("post", "/arena/translate"),
        ("post", "/arena/translate/stream"),
        ("put", "/arena/translate/battle_winner"),
        ("get", "/arena/translate/suggest_model"),
    ],
)
def test_the_template_arenas_routes_are_gone(client, admin_headers, method, path):
    response = getattr(client, method)(path, headers=admin_headers)

    assert response.status_code == 404, response.text
