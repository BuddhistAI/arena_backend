"""Arena Model Pool: admins manage the Arena Models already in the pool.

They edit display names and enable or disable models; nothing is ever
deleted, and nothing changes unless an admin changes it. OpenRouter is the
in-memory ``model_gateway``.
"""

import pytest

from test_arena_model_pool import openrouter_model


@pytest.fixture
def gpt5_in_pool(client, model_gateway, admin_headers):
    model_gateway.models = [openrouter_model("openai/gpt-5", "OpenAI: GPT-5")]
    response = client.post("/arena/models", json={"id": "openai/gpt-5"}, headers=admin_headers)
    assert response.status_code == 201
    return response.json()


def pool_entry(client, admin_headers, model_id):
    pool = client.get("/arena/models", headers=admin_headers).json()
    return next(m for m in pool if m["id"] == model_id)


def test_an_admin_can_change_an_arena_models_display_name(client, gpt5_in_pool, admin_headers):
    response = client.patch(
        "/arena/models/openai/gpt-5", json={"display_name": "GPT-5"}, headers=admin_headers
    )

    assert response.status_code == 200
    assert response.json()["display_name"] == "GPT-5"
    assert response.json()["enabled"] is True
    assert pool_entry(client, admin_headers, "openai/gpt-5")["display_name"] == "GPT-5"


def test_an_admin_can_disable_an_arena_model_and_enable_it_again(client, gpt5_in_pool, admin_headers):
    disabled = client.patch("/arena/models/openai/gpt-5", json={"enabled": False}, headers=admin_headers)

    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False
    assert disabled.json()["display_name"] == "OpenAI: GPT-5"
    assert pool_entry(client, admin_headers, "openai/gpt-5")["enabled"] is False

    enabled = client.patch("/arena/models/openai/gpt-5", json={"enabled": True}, headers=admin_headers)

    assert enabled.status_code == 200
    assert pool_entry(client, admin_headers, "openai/gpt-5")["enabled"] is True


@pytest.mark.parametrize("body", [{"display_name": "Mine"}, {"enabled": False}])
def test_users_who_are_not_admins_cannot_change_an_arena_model(
    client, gpt5_in_pool, user_headers, admin_headers, body
):
    response = client.patch("/arena/models/openai/gpt-5", json=body, headers=user_headers)

    assert response.status_code == 403
    entry = pool_entry(client, admin_headers, "openai/gpt-5")
    assert (entry["display_name"], entry["enabled"]) == ("OpenAI: GPT-5", True)


def test_anonymous_callers_cannot_change_an_arena_model(client, gpt5_in_pool, admin_headers):
    response = client.patch("/arena/models/openai/gpt-5", json={"enabled": False})

    assert response.status_code == 401
    assert pool_entry(client, admin_headers, "openai/gpt-5")["enabled"] is True


def test_changing_a_model_that_is_not_in_the_pool_answers_404(client, gpt5_in_pool, admin_headers):
    response = client.patch(
        "/arena/models/anthropic/claude-sonnet-4.5", json={"enabled": False}, headers=admin_headers
    )

    assert response.status_code == 404
    assert "anthropic/claude-sonnet-4.5" in response.json()["detail"]


@pytest.mark.parametrize(
    "body",
    [
        {"display_name": ""},
        {"display_name": "   "},
        {"id": "openai/gpt-5.1"},  # the OpenRouter id is the key and never changes
        {"added_by": "auth0|someone-else"},
    ],
)
def test_only_a_non_empty_display_name_and_the_enabled_flag_can_be_changed(
    client, gpt5_in_pool, admin_headers, body
):
    response = client.patch("/arena/models/openai/gpt-5", json=body, headers=admin_headers)

    assert response.status_code == 422
    assert pool_entry(client, admin_headers, "openai/gpt-5") == gpt5_in_pool


def test_a_display_name_is_stored_without_surrounding_spaces(client, gpt5_in_pool, admin_headers):
    response = client.patch(
        "/arena/models/openai/gpt-5", json={"display_name": "  GPT-5  "}, headers=admin_headers
    )

    assert response.json()["display_name"] == "GPT-5"


def test_changing_an_arena_model_does_not_need_openrouter(
    client, gpt5_in_pool, model_gateway, admin_headers
):
    model_gateway.fail_next(1, "OpenRouter is down")

    response = client.patch("/arena/models/openai/gpt-5", json={"enabled": False}, headers=admin_headers)

    assert response.status_code == 200


def test_arena_models_can_never_be_deleted(client, gpt5_in_pool, admin_headers):
    response = client.delete("/arena/models/openai/gpt-5", headers=admin_headers)

    assert response.status_code == 405
    assert pool_entry(client, admin_headers, "openai/gpt-5") == gpt5_in_pool


def test_the_openrouter_list_reports_pool_entries_openrouter_no_longer_lists(
    client, model_gateway, admin_headers
):
    model_gateway.models = [
        openrouter_model("openai/gpt-5", "OpenAI: GPT-5"),
        openrouter_model("anthropic/claude-sonnet-4.5", "Anthropic: Claude Sonnet 4.5"),
        openrouter_model("google/gemini-3-pro", "Google: Gemini 3 Pro"),
    ]
    for model_id in ("openai/gpt-5", "anthropic/claude-sonnet-4.5", "google/gemini-3-pro"):
        client.post("/arena/models", json={"id": model_id}, headers=admin_headers)
    client.patch("/arena/models/google/gemini-3-pro", json={"enabled": False}, headers=admin_headers)
    model_gateway.models = [openrouter_model("anthropic/claude-sonnet-4.5", "Anthropic: Claude Sonnet 4.5")]

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 200
    removed = response.json()["removed_by_openrouter"]
    assert [(m["id"], m["display_name"], m["enabled"]) for m in removed] == [
        ("google/gemini-3-pro", "Google: Gemini 3 Pro", False),
        ("openai/gpt-5", "OpenAI: GPT-5", True),
    ]
    assert [m["id"] for m in response.json()["models"]] == ["anthropic/claude-sonnet-4.5"]


def test_nothing_about_a_pool_entry_changes_when_openrouter_drops_or_renames_it(
    client, model_gateway, admin_headers
):
    model_gateway.models = [
        openrouter_model("openai/gpt-5", "OpenAI: GPT-5"),
        openrouter_model("anthropic/claude-sonnet-4.5", "Anthropic: Claude Sonnet 4.5"),
    ]
    for model_id in ("openai/gpt-5", "anthropic/claude-sonnet-4.5"):
        client.post("/arena/models", json={"id": model_id}, headers=admin_headers)
    pool_before = client.get("/arena/models", headers=admin_headers).json()
    model_gateway.models = [openrouter_model("anthropic/claude-sonnet-4.5", "Anthropic: Claude Sonnet 4.5 (renamed)")]

    for _ in range(2):
        assert client.get("/arena/models/openrouter", headers=admin_headers).status_code == 200

    assert client.get("/arena/models", headers=admin_headers).json() == pool_before


def test_a_disabled_model_openrouter_lists_again_stays_disabled(client, gpt5_in_pool, model_gateway, admin_headers):
    client.patch("/arena/models/openai/gpt-5", json={"enabled": False}, headers=admin_headers)
    model_gateway.models = []
    client.get("/arena/models/openrouter", headers=admin_headers)
    model_gateway.models = [openrouter_model("openai/gpt-5", "OpenAI: GPT-5")]

    listing = client.get("/arena/models/openrouter", headers=admin_headers).json()

    assert listing["removed_by_openrouter"] == []
    assert pool_entry(client, admin_headers, "openai/gpt-5")["enabled"] is False
