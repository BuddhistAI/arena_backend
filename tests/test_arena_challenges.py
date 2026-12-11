"""Arena Challenges: an admin creates one for a language pair with its Arena
Prompt and at least two starting Arena Models from OpenRouter, and it is Live
at once with those models as its Arena Model Pool. The admin can rename it,
Close it for good, or delete it while it has no Battles. The Arena Prompt and
the languages never change (ADR 0002). Anyone can list the Live and Closed
Arena Challenges.

OpenRouter is the in-memory ``model_gateway``.
"""

import datetime
from decimal import Decimal

import pytest

from ports.model_gateway import GatewayModel

PROMPT = "Translate the Tibetan text into English. Answer with the translation only."
STARTING_POOL = {
    "openai/gpt-5": "OpenAI: GPT-5",
    "anthropic/claude-sonnet-4.5": "Anthropic: Claude Sonnet 4.5",
}
"""The Arena Models (id: OpenRouter name) a new Arena Challenge starts with,
unless a test says otherwise."""


def openrouter_model(
    model_id,
    name=None,
    released=datetime.datetime(2026, 6, 1),
    input_modalities=("text",),
    output_modalities=("text",),
    prompt_price="0.000003",
    completion_price="0.000015",
):
    """A model as OpenRouter lists it. Prices are USD per token."""
    return GatewayModel(
        id=model_id,
        name=name or model_id,
        input_modalities=tuple(input_modalities),
        output_modalities=tuple(output_modalities),
        prompt_price=Decimal(prompt_price),
        completion_price=Decimal(completion_price),
        released_at=released,
    )


def openrouter_lists(model_gateway, models):
    """Make OpenRouter also list ``models`` ({id: name}) as text models."""
    listed = {model.id for model in model_gateway.models}
    model_gateway.models = model_gateway.models + [
        openrouter_model(model_id, name) for model_id, name in models.items() if model_id not in listed
    ]


@pytest.fixture
def openrouter(model_gateway):
    """OpenRouter, listing the starting pool's models."""
    openrouter_lists(model_gateway, STARTING_POOL)
    return model_gateway


def arena_challenge_fields(**overrides):
    fields = {
        "name": "Tibetan to English",
        "source_language": "bo",
        "target_language": "en",
        "prompt": PROMPT,
        "model_ids": list(STARTING_POOL),
    }
    fields.update(overrides)
    return fields


def create_arena_challenge(client, headers, **overrides):
    return client.post("/arena/challenges", json=arena_challenge_fields(**overrides), headers=headers)


@pytest.fixture
def arena_challenge(client, admin_headers, model_gateway):
    """A Live Arena Challenge with ``STARTING_POOL`` as its Arena Model Pool,
    as the create endpoint returns it. OpenRouter lists those models."""
    openrouter_lists(model_gateway, STARTING_POOL)
    response = create_arena_challenge(client, admin_headers)
    assert response.status_code == 201, response.text
    return response.json()


def pool_of(client, headers, arena_challenge_id):
    """The Arena Challenge's Arena Model Pool, {model id: entry}."""
    response = client.get(f"/arena/challenges/{arena_challenge_id}/models", headers=headers)
    assert response.status_code == 200, response.text
    return {entry["id"]: entry for entry in response.json()}


def listed(client):
    response = client.get("/arena/challenges")
    assert response.status_code == 200, response.text
    return {arena_challenge["id"]: arena_challenge for arena_challenge in response.json()}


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


def test_signed_in_non_admin_cannot_create_an_arena_challenge(client, openrouter, user_headers):
    response = create_arena_challenge(client, user_headers)

    assert response.status_code == 403, response.text
    assert listed(client) == {}


def test_anonymous_visitor_cannot_create_an_arena_challenge(client, openrouter):
    response = create_arena_challenge(client, {})

    assert response.status_code in (401, 403), response.text
    assert listed(client) == {}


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


@pytest.mark.parametrize("arena_challenge_type", ["summary", "", None])
def test_an_unknown_arena_challenge_type_is_refused(client, openrouter, admin_headers, arena_challenge_type):
    response = create_arena_challenge(client, admin_headers, type=arena_challenge_type)

    assert response.status_code == 422, response.text
    assert listed(client) == {}


@pytest.mark.parametrize("field", ["name", "source_language", "target_language", "prompt"])
def test_an_arena_challenge_needs_every_field(client, openrouter, admin_headers, field):
    response = create_arena_challenge(client, admin_headers, **{field: "  " if field != "prompt" else ""})

    assert response.status_code == 422, response.text
    assert listed(client) == {}


@pytest.mark.parametrize(
    "model_ids",
    [[], ["openai/gpt-5"], ["openai/gpt-5", "openai/gpt-5"], ["openai/gpt-5", "  "]],
)
def test_an_arena_challenge_needs_at_least_two_different_starting_models(
    client, openrouter, admin_headers, model_ids
):
    response = create_arena_challenge(client, admin_headers, model_ids=model_ids)

    assert response.status_code == 422, response.text
    assert listed(client) == {}


@pytest.mark.parametrize(
    "refused",
    [
        "anthropic/claude-sonnet-4.6",  # not listed by OpenRouter
        "google/gemini-2.5-flash-image",  # returns images
        "meta-llama/llama-3.3-70b-instruct:free",  # a :free variant
    ],
)
def test_creating_with_a_starting_model_openrouter_does_not_offer_stores_nothing(
    client, openrouter, admin_headers, db, refused
):
    from models import ArenaModel

    openrouter.models = openrouter.models + [
        openrouter_model("google/gemini-2.5-flash-image", output_modalities=("image", "text")),
        openrouter_model("meta-llama/llama-3.3-70b-instruct:free"),
    ]

    response = create_arena_challenge(client, admin_headers, model_ids=["openai/gpt-5", refused])

    assert response.status_code == 400, response.text
    assert refused in response.json()["detail"]
    assert "openai/gpt-5" not in response.json()["detail"]
    assert listed(client) == {}
    assert db.query(ArenaModel).count() == 0


def test_creating_answers_502_and_stores_nothing_when_openrouter_fails(client, openrouter, admin_headers):
    openrouter.fail_next(1, "OpenRouter answered 500 to GET /models")

    response = create_arena_challenge(client, admin_headers)

    assert response.status_code == 502, response.text
    assert "OpenRouter answered 500" in response.json()["detail"]
    assert listed(client) == {}


def rename(client, headers, arena_challenge_id, body):
    return client.patch(f"/arena/challenges/{arena_challenge_id}", json=body, headers=headers)


def test_admin_renames_an_arena_challenge(client, admin_headers, arena_challenge):
    response = rename(client, admin_headers, arena_challenge["id"], {"name": "Tibetan → English"})

    assert response.status_code == 200, response.text
    assert response.json() == {**arena_challenge, "name": "Tibetan → English"}
    assert listed(client)[arena_challenge["id"]]["name"] == "Tibetan → English"


@pytest.mark.parametrize(
    "change",
    [
        {"prompt": "Translate into French."},
        {"source_language": "sa"},
        {"target_language": "zh"},
        {"type": "question_answer"},
        {"status": "live"},
        {"name": "Renamed", "prompt": "Translate into French."},
    ],
)
def test_the_prompt_languages_and_status_cannot_be_changed(client, admin_headers, arena_challenge, change):
    response = rename(client, admin_headers, arena_challenge["id"], change)

    assert response.status_code == 422, response.text
    assert listed(client)[arena_challenge["id"]] == arena_challenge


def test_signed_in_non_admin_cannot_rename(client, user_headers, arena_challenge):
    response = rename(client, user_headers, arena_challenge["id"], {"name": "Renamed"})

    assert response.status_code == 403, response.text
    assert listed(client)[arena_challenge["id"]] == arena_challenge


def test_renaming_an_unknown_arena_challenge_answers_404(client, admin_headers):
    response = rename(client, admin_headers, "00000000-0000-0000-0000-000000000000", {"name": "Renamed"})

    assert response.status_code == 404, response.text


def close(client, headers, arena_challenge_id):
    return client.post(f"/arena/challenges/{arena_challenge_id}/close", headers=headers)


def test_admin_closes_an_arena_challenge_and_it_stays_listed_as_closed(
    client, admin_headers, arena_challenge, clock
):
    clock.set(datetime.datetime(2026, 12, 20, 18, 0))

    response = close(client, admin_headers, arena_challenge["id"])

    assert response.status_code == 200, response.text
    closed = {**arena_challenge, "status": "closed", "closed_at": "2026-12-20T18:00:00"}
    assert response.json() == closed
    assert listed(client)[arena_challenge["id"]] == closed


def test_closing_is_final(client, admin_headers, arena_challenge, clock):
    clock.set(datetime.datetime(2026, 12, 20, 18, 0))
    close(client, admin_headers, arena_challenge["id"])
    clock.advance(datetime.timedelta(days=1))

    closing_again = close(client, admin_headers, arena_challenge["id"])
    reopening = rename(client, admin_headers, arena_challenge["id"], {"status": "live"})

    assert closing_again.status_code == 409, closing_again.text
    assert reopening.status_code == 422, reopening.text
    after = listed(client)[arena_challenge["id"]]
    assert after["status"] == "closed"
    assert after["closed_at"] == "2026-12-20T18:00:00"


def test_a_closed_arena_challenge_can_still_be_renamed(client, admin_headers, arena_challenge):
    close(client, admin_headers, arena_challenge["id"])

    response = rename(client, admin_headers, arena_challenge["id"], {"name": "Tibetan to English (2026)"})

    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Tibetan to English (2026)"
    assert response.json()["status"] == "closed"


def test_signed_in_non_admin_cannot_close(client, user_headers, arena_challenge):
    response = close(client, user_headers, arena_challenge["id"])

    assert response.status_code == 403, response.text
    assert listed(client)[arena_challenge["id"]]["status"] == "live"


def test_closing_an_unknown_arena_challenge_answers_404(client, admin_headers):
    response = close(client, admin_headers, "00000000-0000-0000-0000-000000000000")

    assert response.status_code == 404, response.text


def delete(client, headers, arena_challenge_id):
    return client.delete(f"/arena/challenges/{arena_challenge_id}", headers=headers)


def test_admin_deletes_an_arena_challenge_without_battles(client, admin_headers, arena_challenge):
    response = delete(client, admin_headers, arena_challenge["id"])

    assert response.status_code == 204, response.text
    assert listed(client) == {}


def test_signed_in_non_admin_cannot_delete(client, user_headers, arena_challenge):
    response = delete(client, user_headers, arena_challenge["id"])

    assert response.status_code == 403, response.text
    assert arena_challenge["id"] in listed(client)


def test_deleting_an_unknown_arena_challenge_answers_404(client, admin_headers):
    response = delete(client, admin_headers, "00000000-0000-0000-0000-000000000000")

    assert response.status_code == 404, response.text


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
