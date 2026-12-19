"""Arena Models from an inference provider configured besides OpenRouter
(ADR 0005), here Monlam Melong, can be starting models like any OpenRouter
model.

The gateway is the in-memory ``model_gateway``, listing OpenRouter's models
and Monlam's.
"""

import datetime
from decimal import Decimal
import pytest
from ports.model_gateway import GatewayModel, Usage
from test_battle_start import read_battle, start_battle  # noqa: F401
from arena_setup import STARTING_POOL, arena_challenge, create_arena_challenge, openrouter_lists, openrouter_model, pool_of, remove_from_pool  # noqa: F401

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


def test_monlam_melong_can_be_a_starting_model(client, monlam, admin_headers):
    openrouter_lists(monlam, STARTING_POOL)

    response = create_arena_challenge(client, admin_headers, model_ids=["openai/gpt-5", MELONG])

    assert response.status_code == 201, response.text
    pool = pool_of(client, admin_headers, response.json()["id"])
    assert pool[MELONG]["display_name"] == "Monlam Melong 2.8"


