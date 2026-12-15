"""Arena Model Pools: admins pick each Arena Challenge's Arena Models from
OpenRouter's live list.

OpenRouter is the in-memory ``model_gateway``; each test sets the models it
lists.
"""

from datetime import datetime

import pytest

from test_arena_challenges import (  # noqa: F401  (arena_challenge, openrouter are fixtures)
    STARTING_POOL,
    arena_challenge,
    create_arena_challenge,
    openrouter,
    openrouter_model,
    pool_of,
)

GPT = "openai/gpt-5"
CLAUDE = "anthropic/claude-sonnet-4.5"
GEMINI = "google/gemini-3-pro"


def pool_path(arena_challenge_id):
    return f"/arena/challenges/{arena_challenge_id}/models"


def add(client, headers, arena_challenge_id, model_id):
    return client.post(pool_path(arena_challenge_id), json={"id": model_id}, headers=headers)


def test_admin_sees_openrouter_text_models_newest_first_with_release_date_and_price(
    client, model_gateway, admin_headers
):
    model_gateway.models = [
        openrouter_model(CLAUDE, "Anthropic: Claude Sonnet 4.5", datetime(2025, 9, 29)),
        openrouter_model(
            GPT,
            "OpenAI: GPT-5",
            datetime(2025, 8, 7, 17, 30),
            prompt_price="0.00000125",
            completion_price="0.00001",
        ),
        openrouter_model(GEMINI, "Google: Gemini 3 Pro", datetime(2026, 11, 18)),
    ]

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 200
    models = response.json()["models"]
    assert [m["id"] for m in models] == [GEMINI, CLAUDE, GPT]
    assert models[2] == {
        "id": GPT,
        "name": "OpenAI: GPT-5",
        "provider": "OpenRouter",
        "released_at": "2025-08-07T17:30:00",
        "prompt_price_per_million": "1.25",
        "completion_price_per_million": "10",
        "supports_tools": False,
    }


def test_the_openrouter_list_leaves_out_models_that_do_not_take_and_return_text_and_free_variants(
    client, model_gateway, admin_headers
):
    model_gateway.models = [
        openrouter_model(CLAUDE, input_modalities=("text", "image")),
        openrouter_model("google/gemini-2.5-flash-image", input_modalities=("text", "image"), output_modalities=("image", "text")),
        openrouter_model("openai/whisper-ish", input_modalities=("audio",)),
        openrouter_model("meta-llama/llama-3.3-70b-instruct"),
        openrouter_model("meta-llama/llama-3.3-70b-instruct:free", prompt_price="0", completion_price="0"),
    ]

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 200
    assert sorted(m["id"] for m in response.json()["models"]) == [CLAUDE, "meta-llama/llama-3.3-70b-instruct"]


def test_an_arena_challenges_openrouter_list_marks_the_models_in_its_pool(
    client, arena_challenge, openrouter, admin_headers
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI, "Google: Gemini 3 Pro", datetime(2026, 11, 18))]

    response = client.get(f"{pool_path(arena_challenge['id'])}/openrouter", headers=admin_headers)

    assert response.status_code == 200, response.text
    models = response.json()["models"]
    assert [(m["id"], m["in_pool"]) for m in models] == [(GEMINI, False), (CLAUDE, True), (GPT, True)]
    assert models[0]["name"] == "Google: Gemini 3 Pro"
    assert models[0]["prompt_price_per_million"] == "3"
    assert response.json()["removed_by_openrouter"] == []


def test_an_arena_challenges_openrouter_list_marks_only_its_own_pool(
    client, arena_challenge, openrouter, admin_headers
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI)]
    other = create_arena_challenge(
        client, admin_headers, name="Tibetan to Chinese", target_language="zh", model_ids=[GPT, GEMINI]
    ).json()

    models = client.get(f"{pool_path(other['id'])}/openrouter", headers=admin_headers).json()["models"]

    assert {m["id"]: m["in_pool"] for m in models} == {GPT: True, GEMINI: True, CLAUDE: False}


@pytest.fixture
def admin(make_user):
    return make_user("admin", name="pool-admin")


def test_an_added_model_joins_the_arena_challenges_pool_under_openrouters_name(
    client, arena_challenge, openrouter, admin, headers_for, clock
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI, "Google: Gemini 3 Pro")]
    clock.set(datetime(2026, 12, 9, 10, 0))

    response = add(client, headers_for(admin), arena_challenge["id"], GEMINI)

    assert response.status_code == 201, response.text
    added = {"id": GEMINI, "display_name": "Google: Gemini 3 Pro", "added_by": admin.id, "added_at": "2026-12-09T10:00:00"}
    assert response.json() == added
    pool = pool_of(client, headers_for(admin), arena_challenge["id"])
    assert pool[GEMINI] == added
    assert set(pool) == {GPT, CLAUDE, GEMINI}


def test_the_pool_is_listed_by_display_name(client, arena_challenge, openrouter, admin_headers):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI, "Google: Gemini 3 Pro")]
    add(client, admin_headers, arena_challenge["id"], GEMINI)

    response = client.get(pool_path(arena_challenge["id"]), headers=admin_headers)

    assert [m["display_name"] for m in response.json()] == [
        "Anthropic: Claude Sonnet 4.5",
        "Google: Gemini 3 Pro",
        "OpenAI: GPT-5",
    ]


def test_one_arena_model_can_be_in_several_pools_under_one_display_name(
    client, arena_challenge, openrouter, admin_headers, make_user, headers_for
):
    client.patch(f"/arena/models/{GPT}", json={"display_name": "GPT-5"}, headers=admin_headers)
    other = create_arena_challenge(
        client, admin_headers, name="Tibetan to Chinese", target_language="zh", model_ids=[CLAUDE, GPT]
    ).json()
    second_admin = make_user("admin", name="second-admin")
    openrouter.models = openrouter.models + [openrouter_model(GEMINI, "Google: Gemini 3 Pro")]
    add(client, headers_for(second_admin), arena_challenge["id"], GEMINI)
    added_again = add(client, admin_headers, other["id"], GEMINI)

    assert added_again.status_code == 201, added_again.text
    assert pool_of(client, admin_headers, other["id"])[GPT]["display_name"] == "GPT-5"
    assert pool_of(client, admin_headers, other["id"])[GEMINI]["display_name"] == "Google: Gemini 3 Pro"
    arena_model = client.patch(f"/arena/models/{GEMINI}", json={"display_name": "Gemini 3 Pro"}, headers=admin_headers)
    assert arena_model.json()["added_by"] == second_admin.id
    assert pool_of(client, admin_headers, arena_challenge["id"])[GEMINI]["display_name"] == "Gemini 3 Pro"
    assert pool_of(client, admin_headers, other["id"])[GEMINI]["display_name"] == "Gemini 3 Pro"


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic/claude-sonnet-4.6",  # not listed by OpenRouter
        "google/gemini-2.5-flash-image",  # returns images
        "meta-llama/llama-3.3-70b-instruct:free",  # a :free variant
    ],
)
def test_adding_a_model_openrouter_does_not_offer_as_a_text_model_is_refused(
    client, arena_challenge, openrouter, admin_headers, model_id
):
    openrouter.models = openrouter.models + [
        openrouter_model("google/gemini-2.5-flash-image", output_modalities=("image", "text")),
        openrouter_model("meta-llama/llama-3.3-70b-instruct:free"),
    ]

    response = add(client, admin_headers, arena_challenge["id"], model_id)

    assert response.status_code == 400
    assert model_id in response.json()["detail"]
    assert set(pool_of(client, admin_headers, arena_challenge["id"])) == set(STARTING_POOL)


def test_adding_a_model_already_in_this_pool_is_refused(client, arena_challenge, admin_headers):
    before = pool_of(client, admin_headers, arena_challenge["id"])

    response = add(client, admin_headers, arena_challenge["id"], GPT)

    assert response.status_code == 409
    assert pool_of(client, admin_headers, arena_challenge["id"]) == before


def test_a_closed_arena_challenges_pool_cannot_change(client, arena_challenge, openrouter, admin_headers):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI)]
    client.post(f"/arena/challenges/{arena_challenge['id']}/close", headers=admin_headers)
    before = pool_of(client, admin_headers, arena_challenge["id"])

    added = add(client, admin_headers, arena_challenge["id"], GEMINI)
    removed = client.delete(f"{pool_path(arena_challenge['id'])}/{GPT}", headers=admin_headers)

    assert added.status_code == 409, added.text
    assert removed.status_code == 409, removed.text
    assert "Closed" in added.json()["detail"]
    assert pool_of(client, admin_headers, arena_challenge["id"]) == before


UNKNOWN = "00000000-0000-0000-0000-000000000000"


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("get", pool_path(UNKNOWN), None),
        ("get", f"{pool_path(UNKNOWN)}/openrouter", None),
        ("post", pool_path(UNKNOWN), {"id": GPT}),
        ("delete", f"{pool_path(UNKNOWN)}/{GPT}", None),
    ],
)
def test_the_pool_of_an_unknown_arena_challenge_answers_404(client, openrouter, admin_headers, method, path, body):
    response = client.request(method, path, json=body, headers=admin_headers)

    assert response.status_code == 404, response.text


def pool_endpoints(arena_challenge_id):
    return [
        ("get", pool_path(arena_challenge_id), None),
        ("get", f"{pool_path(arena_challenge_id)}/openrouter", None),
        ("post", pool_path(arena_challenge_id), {"id": GEMINI}),
        ("delete", f"{pool_path(arena_challenge_id)}/{GPT}", None),
        ("get", "/arena/models/openrouter", None),
        ("patch", f"/arena/models/{GPT}", {"display_name": "Mine"}),
    ]


@pytest.mark.parametrize("endpoint", range(6))
def test_users_who_are_not_admins_are_refused_every_pool_endpoint(
    client, arena_challenge, openrouter, user_headers, admin_headers, endpoint
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI)]
    before = pool_of(client, admin_headers, arena_challenge["id"])
    method, path, body = pool_endpoints(arena_challenge["id"])[endpoint]

    response = client.request(method, path, json=body, headers=user_headers)

    assert response.status_code == 403
    assert pool_of(client, admin_headers, arena_challenge["id"]) == before


@pytest.mark.parametrize("endpoint", range(6))
def test_anonymous_callers_are_asked_to_sign_in_on_every_pool_endpoint(
    client, arena_challenge, openrouter, admin_headers, endpoint
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI)]
    before = pool_of(client, admin_headers, arena_challenge["id"])
    method, path, body = pool_endpoints(arena_challenge["id"])[endpoint]

    response = client.request(method, path, json=body)

    assert response.status_code == 401
    assert pool_of(client, admin_headers, arena_challenge["id"]) == before


@pytest.fixture
def no_inference_provider_configured(app, client, monkeypatch):
    """The real gateway, with no inference provider's key in the
    environment: neither ``OPENROUTER_API_KEY`` nor any configured
    provider."""
    from ports import model_gateway

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ARENA_MODEL_PROVIDERS", raising=False)
    model_gateway._model_gateway_from_env.cache_clear()
    app.dependency_overrides.pop(model_gateway.get_model_gateway)
    yield
    model_gateway._model_gateway_from_env.cache_clear()


def gateway_endpoints(arena_challenge_id):
    from test_arena_challenges import arena_challenge_fields

    return [
        ("get", "/arena/models/openrouter", None),
        ("get", f"{pool_path(arena_challenge_id)}/openrouter", None),
        ("post", pool_path(arena_challenge_id), {"id": GEMINI}),
        ("post", "/arena/challenges", arena_challenge_fields(name="Tibetan to Chinese")),
    ]


@pytest.mark.parametrize("endpoint", range(4))
def test_listing_adding_and_creating_answer_503_without_any_inference_provider_key(
    client, arena_challenge, no_inference_provider_configured, admin_headers, endpoint
):
    before = pool_of(client, admin_headers, arena_challenge["id"])
    method, path, body = gateway_endpoints(arena_challenge["id"])[endpoint]

    response = client.request(method, path, json=body, headers=admin_headers)

    assert response.status_code == 503
    assert "no inference provider configured" in response.json()["detail"]
    assert pool_of(client, admin_headers, arena_challenge["id"]) == before
    assert len(client.get("/arena/challenges").json()) == 1


def test_the_pool_can_be_read_and_changed_without_any_inference_provider_key(
    client, arena_challenge, no_inference_provider_configured, admin_headers
):
    removed = client.delete(f"{pool_path(arena_challenge['id'])}/{GPT}", headers=admin_headers)
    renamed = client.patch(f"/arena/models/{CLAUDE}", json={"display_name": "Claude"}, headers=admin_headers)

    assert (removed.status_code, renamed.status_code) == (204, 200)
    assert list(pool_of(client, admin_headers, arena_challenge["id"])) == [CLAUDE]


@pytest.mark.parametrize("endpoint", range(3))
def test_listing_and_adding_answer_502_when_openrouter_fails(
    client, arena_challenge, openrouter, admin_headers, endpoint
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI)]
    before = pool_of(client, admin_headers, arena_challenge["id"])
    openrouter.fail_next(1, "OpenRouter answered 500 to GET /models")
    method, path, body = gateway_endpoints(arena_challenge["id"])[endpoint]

    response = client.request(method, path, json=body, headers=admin_headers)

    assert response.status_code == 502
    assert "OpenRouter answered 500" in response.json()["detail"]
    assert pool_of(client, admin_headers, arena_challenge["id"]) == before


def test_a_router_whose_price_varies_is_listed_without_a_price(client, model_gateway, admin_headers):
    """OpenRouter gives routers that pick a model per request a price of -1."""
    model_gateway.models = [openrouter_model("openrouter/fusion", prompt_price="-1", completion_price="-1")]

    models = client.get("/arena/models/openrouter", headers=admin_headers).json()["models"]

    assert models[0]["prompt_price_per_million"] is None
    assert models[0]["completion_price_per_million"] is None
