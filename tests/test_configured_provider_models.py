"""Arena Models from an inference provider configured besides OpenRouter
(ADR 0005), here Monlam Melong: listed with its provider, added to an Arena
Model Pool, picked as a starting model, run in Try prompt and drawn into
Battles like any OpenRouter model.

The gateway is the in-memory ``model_gateway``, listing OpenRouter's models
and Monlam's.
"""

import datetime
from decimal import Decimal

import pytest

from ports.model_gateway import GatewayModel, Usage
from test_arena_challenges import (  # noqa: F401  (arena_challenge is a fixture)
    STARTING_POOL,
    arena_challenge,
    create_arena_challenge,
    openrouter_lists,
    openrouter_model,
    pool_of,
)
from test_arena_try_prompt import TEXT, try_prompt
from test_battle_start import read_battle, remove_from_pool, start_battle

MELONG = "monlam/melong-2.8"


def monlam_melong():
    """Monlam Melong 2.8, as the configured provider lists it."""
    return GatewayModel(
        id=MELONG,
        name="Monlam Melong 2.8",
        input_modalities=("text",),
        output_modalities=("text",),
        prompt_price=Decimal("0.80") / 1_000_000,
        completion_price=Decimal("2.16") / 1_000_000,
        released_at=datetime.datetime(2026, 10, 1),
        provider="Monlam",
    )


@pytest.fixture
def monlam(model_gateway):
    """The gateway, listing Monlam Melong besides OpenRouter's models."""
    model_gateway.models = model_gateway.models + [monlam_melong()]
    return model_gateway


def test_every_listed_model_carries_its_inference_provider(client, monlam, admin_headers):
    openrouter_lists(monlam, {"openai/gpt-5": "OpenAI: GPT-5"})

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 200
    assert {m["id"]: m["provider"] for m in response.json()["models"]} == {
        MELONG: "Monlam",
        "openai/gpt-5": "OpenRouter",
    }
    assert response.json()["models"][0] == {
        "id": MELONG,
        "name": "Monlam Melong 2.8",
        "provider": "Monlam",
        "released_at": "2026-10-01T00:00:00",
        "prompt_price_per_million": "0.8",
        "completion_price_per_million": "2.16",
        "supports_tools": False,
    }


def test_monlam_melong_joins_a_pool_under_its_configured_name_and_is_marked_in_it(
    client, arena_challenge, monlam, admin_headers
):
    added = client.post(
        f"/arena/challenges/{arena_challenge['id']}/models", json={"id": MELONG}, headers=admin_headers
    )

    assert added.status_code == 201, added.text
    assert pool_of(client, admin_headers, arena_challenge["id"])[MELONG]["display_name"] == "Monlam Melong 2.8"
    listing = client.get(f"/arena/challenges/{arena_challenge['id']}/models/openrouter", headers=admin_headers)
    melong = next(m for m in listing.json()["models"] if m["id"] == MELONG)
    assert (melong["provider"], melong["in_pool"]) == ("Monlam", True)
    assert listing.json()["removed_by_openrouter"] == []


def test_monlam_melong_can_be_a_starting_model(client, monlam, admin_headers):
    openrouter_lists(monlam, STARTING_POOL)

    response = create_arena_challenge(client, admin_headers, model_ids=["openai/gpt-5", MELONG])

    assert response.status_code == 201, response.text
    pool = pool_of(client, admin_headers, response.json()["id"])
    assert pool[MELONG]["display_name"] == "Monlam Melong 2.8"


def test_monlam_melong_runs_in_try_prompt(client, monlam, admin_headers):
    monlam.script(
        MELONG,
        output="Greetings and good fortune.",
        usage=Usage(31, 7, Decimal("0.000123"), "melong-2.8", "Monlam"),
    )

    response = try_prompt(client, admin_headers, model_id=MELONG)

    assert response.status_code == 200, response.text
    assert response.json()["output"] == "Greetings and good fortune."
    assert response.json()["usage"]["provider"] == "Monlam"
    assert [call.user for call in monlam.calls] == [TEXT]


def test_a_battle_that_draws_monlam_melong_records_its_usage_with_provider_monlam(
    client, arena_challenge, monlam, user_headers, admin_headers, battle_worker
):
    # A pool of Monlam Melong and one OpenRouter model, so every Battle draws it.
    client.post(f"/arena/challenges/{arena_challenge['id']}/models", json={"id": MELONG}, headers=admin_headers)
    remove_from_pool(client, admin_headers, arena_challenge["id"], "anthropic/claude-sonnet-4.5")
    monlam.script(MELONG, output="A bodhisattva.", usage=Usage(14, 6, Decimal("0.000123"), "melong-2.8", "Monlam"))

    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    battle = read_battle(client, admin_headers, battle_id)
    assert battle["status"] == "ready"
    sides = {battle["model_a"]["id"]: battle["usage_a"], battle["model_b"]["id"]: battle["usage_b"]}
    assert sides[MELONG] == {
        "prompt_tokens": 14,
        "completion_tokens": 6,
        "cost_usd": "0.000123",
        "served_model": "melong-2.8",
        "provider": "Monlam",
    }


def test_a_battle_drawing_a_model_whose_provider_has_no_key_fails_and_the_worker_goes_on(
    client, arena_challenge, monlam, user_headers, admin_headers, battle_queue
):
    import database
    from battle_worker import BattleWorker
    from ports.routing_model_gateway import RoutingModelGateway
    from test_routing_model_gateway import FakeSession, environment_without

    client.post(f"/arena/challenges/{arena_challenge['id']}/models", json={"id": MELONG}, headers=admin_headers)
    remove_from_pool(client, admin_headers, arena_challenge["id"], "anthropic/claude-sonnet-4.5")
    # The server's gateway: OpenRouter has a key, Monlam doesn't.
    production = RoutingModelGateway.from_env(environment_without("MONLAM_API_KEY"), session=FakeSession())
    worker = BattleWorker(battle_queue=battle_queue, session_factory=database.SessionLocal, gateway=production)

    failed = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    worker.drain()
    client.post(
        f"/arena/challenges/{arena_challenge['id']}/models",
        json={"id": "anthropic/claude-sonnet-4.5"},
        headers=admin_headers,
    )
    remove_from_pool(client, admin_headers, arena_challenge["id"], MELONG)
    ready = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    worker.drain()

    battle = read_battle(client, admin_headers, failed)
    assert battle["status"] == "failed"
    assert "MONLAM_API_KEY is not set" in battle["error_message"]
    assert read_battle(client, admin_headers, ready)["status"] == "ready"


def test_removed_by_openrouter_holds_the_pool_members_no_configured_provider_lists(
    client, arena_challenge, monlam, admin_headers
):
    client.post(f"/arena/challenges/{arena_challenge['id']}/models", json={"id": MELONG}, headers=admin_headers)
    # OpenRouter stops listing GPT-5; Monlam still lists Melong.
    monlam.models = [model for model in monlam.models if model.id != "openai/gpt-5"]

    listing = client.get(f"/arena/challenges/{arena_challenge['id']}/models/openrouter", headers=admin_headers)

    assert [member["id"] for member in listing.json()["removed_by_openrouter"]] == ["openai/gpt-5"]


def test_a_monlam_model_no_longer_listed_by_any_provider_is_removed_by_openrouter(
    client, arena_challenge, monlam, admin_headers
):
    client.post(f"/arena/challenges/{arena_challenge['id']}/models", json={"id": MELONG}, headers=admin_headers)
    # Monlam's key was taken away, so the gateway lists only OpenRouter's models.
    monlam.models = [model for model in monlam.models if model.id != MELONG]

    listing = client.get(f"/arena/challenges/{arena_challenge['id']}/models/openrouter", headers=admin_headers)

    assert [member["id"] for member in listing.json()["removed_by_openrouter"]] == [MELONG]


def test_adding_a_model_no_inference_provider_lists_answers_400_saying_so(
    client, arena_challenge, monlam, admin_headers
):
    response = client.post(
        f"/arena/challenges/{arena_challenge['id']}/models", json={"id": "monlam/melong-3"}, headers=admin_headers
    )

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "No inference provider lists monlam/melong-3 as a text model that can join an Arena Model Pool."
    )


def test_a_starting_model_no_inference_provider_lists_answers_400_saying_so(client, monlam, admin_headers):
    openrouter_lists(monlam, STARTING_POOL)

    response = create_arena_challenge(client, admin_headers, model_ids=["openai/gpt-5", "monlam/melong-3"])

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "No inference provider lists monlam/melong-3 as a text model that can join an Arena Model Pool."
    )


def test_a_failed_model_list_answers_502_naming_the_inference_provider_that_failed(client, monlam, admin_headers):
    monlam.fail_next(1, "OpenRouter answered 500 to GET /models")

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 502
    assert response.json()["detail"] == "An inference provider failed: OpenRouter answered 500 to GET /models"


def test_the_api_docs_speak_of_inference_providers_where_not_only_openrouter_is_meant(client):
    docs = client.get("/openapi.json").json()
    add = docs["paths"]["/arena/challenges/{arena_challenge_id}/models"]["post"]["responses"]
    create = docs["paths"]["/arena/challenges"]["post"]["responses"]
    schemas = docs["components"]["schemas"]

    for responses in (add, create):
        for status in ("400", "502", "503"):
            assert "inference provider" in responses[status]["description"], (status, responses[status])
    removed = schemas["OpenRouterPoolListRead"]["properties"]["removed_by_openrouter"]
    assert "inference provider" in removed["description"]
    assert "OpenRouter" not in schemas["ArenaModelAdd"]["properties"]["id"]["description"]


def test_a_configured_model_whose_prefix_openrouter_starts_using_is_left_out_and_the_list_still_answers(
    app, client, admin_headers
):
    from ports.model_gateway import get_model_gateway
    from test_routing_model_gateway import OpenRouterLists, gateway

    # The server's gateway; after startup OpenRouter lists a model under Monlam's prefix.
    production = gateway(OpenRouterLists(later=["monlam/melong-2.8-instruct"]))
    app.dependency_overrides[get_model_gateway] = lambda: production

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 200, response.text
    assert sorted(m["id"] for m in response.json()["models"]) == ["monlam/melong-2.8-instruct", "openai/gpt-5"]
