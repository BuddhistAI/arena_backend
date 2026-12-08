"""Arena Model Pool: admins pick Arena Models from OpenRouter's live list.

OpenRouter is the in-memory ``model_gateway``; each test sets the models it
lists.
"""

from datetime import datetime
from decimal import Decimal

import pytest

from ports.model_gateway import GatewayModel


def openrouter_model(
    model_id,
    name=None,
    released=datetime(2026, 6, 1),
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


def test_admin_sees_openrouter_text_models_newest_first_with_release_date_and_price(
    client, model_gateway, admin_headers
):
    model_gateway.models = [
        openrouter_model("anthropic/claude-sonnet-4.5", "Anthropic: Claude Sonnet 4.5", datetime(2025, 9, 29)),
        openrouter_model(
            "openai/gpt-5",
            "OpenAI: GPT-5",
            datetime(2025, 8, 7, 17, 30),
            prompt_price="0.00000125",
            completion_price="0.00001",
        ),
        openrouter_model("google/gemini-3-pro", "Google: Gemini 3 Pro", datetime(2026, 11, 18)),
    ]

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 200
    models = response.json()["models"]
    assert [m["id"] for m in models] == [
        "google/gemini-3-pro",
        "anthropic/claude-sonnet-4.5",
        "openai/gpt-5",
    ]
    assert models[2] == {
        "id": "openai/gpt-5",
        "name": "OpenAI: GPT-5",
        "released_at": "2025-08-07T17:30:00",
        "prompt_price_per_million": "1.25",
        "completion_price_per_million": "10",
        "in_pool": False,
    }


def test_the_openrouter_list_leaves_out_models_that_do_not_take_and_return_text_and_free_variants(
    client, model_gateway, admin_headers
):
    model_gateway.models = [
        openrouter_model("anthropic/claude-sonnet-4.5", input_modalities=("text", "image")),
        openrouter_model("google/gemini-2.5-flash-image", input_modalities=("text", "image"), output_modalities=("image", "text")),
        openrouter_model("openai/whisper-ish", input_modalities=("audio",)),
        openrouter_model("meta-llama/llama-3.3-70b-instruct"),
        openrouter_model("meta-llama/llama-3.3-70b-instruct:free", prompt_price="0", completion_price="0"),
    ]

    response = client.get("/arena/models/openrouter", headers=admin_headers)

    assert response.status_code == 200
    assert sorted(m["id"] for m in response.json()["models"]) == [
        "anthropic/claude-sonnet-4.5",
        "meta-llama/llama-3.3-70b-instruct",
    ]


@pytest.fixture
def admin(make_user):
    return make_user("admin", name="pool-admin")


def test_an_added_model_joins_the_pool_enabled_under_openrouters_name(
    client, model_gateway, admin, headers_for
):
    model_gateway.models = [openrouter_model("anthropic/claude-sonnet-4.5", "Anthropic: Claude Sonnet 4.5")]

    response = client.post(
        "/arena/models", json={"id": "anthropic/claude-sonnet-4.5"}, headers=headers_for(admin)
    )

    assert response.status_code == 201
    added = response.json()
    assert added["id"] == "anthropic/claude-sonnet-4.5"
    assert added["display_name"] == "Anthropic: Claude Sonnet 4.5"
    assert added["enabled"] is True
    assert added["added_by"] == admin.id
    pool = client.get("/arena/models", headers=headers_for(admin)).json()
    assert [(m["id"], m["display_name"], m["enabled"]) for m in pool] == [
        ("anthropic/claude-sonnet-4.5", "Anthropic: Claude Sonnet 4.5", True)
    ]


def test_models_already_in_the_pool_are_marked_in_the_openrouter_list(client, model_gateway, admin_headers):
    model_gateway.models = [openrouter_model("anthropic/claude-sonnet-4.5"), openrouter_model("openai/gpt-5")]
    client.post("/arena/models", json={"id": "openai/gpt-5"}, headers=admin_headers)

    models = client.get("/arena/models/openrouter", headers=admin_headers).json()["models"]

    assert {m["id"]: m["in_pool"] for m in models} == {
        "anthropic/claude-sonnet-4.5": False,
        "openai/gpt-5": True,
    }


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic/claude-sonnet-4.6",  # not listed by OpenRouter
        "google/gemini-2.5-flash-image",  # returns images
        "meta-llama/llama-3.3-70b-instruct:free",  # a :free variant
    ],
)
def test_adding_a_model_openrouter_does_not_offer_as_a_text_model_is_refused(
    client, model_gateway, admin_headers, model_id
):
    model_gateway.models = [
        openrouter_model("anthropic/claude-sonnet-4.5"),
        openrouter_model("google/gemini-2.5-flash-image", output_modalities=("image", "text")),
        openrouter_model("meta-llama/llama-3.3-70b-instruct:free"),
    ]

    response = client.post("/arena/models", json={"id": model_id}, headers=admin_headers)

    assert response.status_code == 400
    assert model_id in response.json()["detail"]
    assert client.get("/arena/models", headers=admin_headers).json() == []


def test_adding_a_model_already_in_the_pool_is_refused(client, model_gateway, admin_headers):
    model_gateway.models = [openrouter_model("openai/gpt-5", "OpenAI: GPT-5")]
    client.post("/arena/models", json={"id": "openai/gpt-5"}, headers=admin_headers)

    response = client.post("/arena/models", json={"id": "openai/gpt-5"}, headers=admin_headers)

    assert response.status_code == 409
    assert len(client.get("/arena/models", headers=admin_headers).json()) == 1


POOL_ENDPOINTS = [
    ("get", "/arena/models", None),
    ("get", "/arena/models/openrouter", None),
    ("post", "/arena/models", {"id": "openai/gpt-5"}),
]


@pytest.mark.parametrize("method, path, body", POOL_ENDPOINTS)
def test_users_who_are_not_admins_are_refused_every_pool_endpoint(
    client, model_gateway, user_headers, admin_headers, method, path, body
):
    model_gateway.models = [openrouter_model("openai/gpt-5")]

    response = client.request(method, path, json=body, headers=user_headers)

    assert response.status_code == 403
    assert client.get("/arena/models", headers=admin_headers).json() == []


@pytest.mark.parametrize("method, path, body", POOL_ENDPOINTS)
def test_anonymous_callers_are_asked_to_sign_in_on_every_pool_endpoint(
    client, model_gateway, admin_headers, method, path, body
):
    model_gateway.models = [openrouter_model("openai/gpt-5")]

    response = client.request(method, path, json=body)

    assert response.status_code == 401
    assert client.get("/arena/models", headers=admin_headers).json() == []


@pytest.fixture
def openrouter_not_configured(app, client, monkeypatch):
    """The real gateway, with no ``OPENROUTER_API_KEY`` in the environment."""
    from ports import model_gateway

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    model_gateway._openrouter_model_gateway.cache_clear()
    app.dependency_overrides.pop(model_gateway.get_model_gateway)
    yield
    model_gateway._openrouter_model_gateway.cache_clear()


@pytest.mark.parametrize(
    "method, path, body",
    [("get", "/arena/models/openrouter", None), ("post", "/arena/models", {"id": "openai/gpt-5"})],
)
def test_listing_and_adding_answer_503_without_an_openrouter_key(
    client, openrouter_not_configured, admin_headers, method, path, body
):
    response = client.request(method, path, json=body, headers=admin_headers)

    assert response.status_code == 503
    assert "OPENROUTER_API_KEY" in response.json()["detail"]


def test_the_pool_can_be_read_without_an_openrouter_key(client, openrouter_not_configured, admin_headers):
    response = client.get("/arena/models", headers=admin_headers)

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    "method, path, body",
    [("get", "/arena/models/openrouter", None), ("post", "/arena/models", {"id": "openai/gpt-5"})],
)
def test_listing_and_adding_answer_502_when_openrouter_fails(
    client, model_gateway, admin_headers, method, path, body
):
    model_gateway.models = [openrouter_model("openai/gpt-5")]
    model_gateway.fail_next(1, "OpenRouter answered 500 to GET /models")

    response = client.request(method, path, json=body, headers=admin_headers)

    assert response.status_code == 502
    assert "OpenRouter answered 500" in response.json()["detail"]
    assert client.get("/arena/models", headers=admin_headers).json() == []


def test_a_router_whose_price_varies_is_listed_without_a_price(client, model_gateway, admin_headers):
    """OpenRouter gives routers that pick a model per request a price of -1."""
    model_gateway.models = [openrouter_model("openrouter/fusion", prompt_price="-1", completion_price="-1")]

    models = client.get("/arena/models/openrouter", headers=admin_headers).json()["models"]

    assert models[0]["prompt_price_per_million"] is None
    assert models[0]["completion_price_per_million"] is None
