"""Starting a Battle: a signed-in user picks a Live Arena Challenge and enters
a text; two different Arena Models from that Arena Challenge's Arena Model
Pool translate it with the Arena Prompt
and nothing else. The start answers 202 at once; the Battle generation worker
(drained by the test) runs both sides and sets the Battle to ready.

OpenRouter is the in-memory ``model_gateway``.
"""

from decimal import Decimal

import pytest

from ports.model_gateway import GENERATION_SETTINGS, Usage
from test_arena_challenges import (  # noqa: F401  (arena_challenge is a fixture)
    PROMPT,
    STARTING_POOL,
    arena_challenge,
    create_arena_challenge,
    openrouter_lists,
)
from test_arena_model_pool import no_inference_provider_configured  # noqa: F401

POOL = STARTING_POOL
TEXT = "བྱང་ཆུབ་སེམས་དཔའ།"


def add_to_pool(client, model_gateway, admin_headers, arena_challenge_id, models):
    """Put ``models`` ({id: OpenRouter name}) in the Arena Challenge's Arena
    Model Pool."""
    openrouter_lists(model_gateway, models)
    for model_id in models:
        response = client.post(
            f"/arena/challenges/{arena_challenge_id}/models", json={"id": model_id}, headers=admin_headers
        )
        assert response.status_code == 201, response.text


def remove_from_pool(client, admin_headers, arena_challenge_id, model_id):
    response = client.delete(f"/arena/challenges/{arena_challenge_id}/models/{model_id}", headers=admin_headers)
    assert response.status_code == 204, response.text


@pytest.fixture
def pool(arena_challenge):
    """The two Arena Models in ``arena_challenge``'s Arena Model Pool."""
    return POOL


def start_battle(client, headers, arena_challenge_id, input_text=TEXT):
    return client.post(
        "/arena/battles",
        json={"arena_challenge_id": arena_challenge_id, "input_text": input_text},
        headers=headers,
    )


def read_battle(client, headers, battle_id):
    response = client.get(f"/arena/battles/{battle_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_started_battle_is_generating_then_ready_with_both_outputs_and_usage(
    client, pool, arena_challenge, user_headers, admin_headers, model_gateway, battle_worker
):
    model_gateway.script(
        "openai/gpt-5",
        output="The bodhisattva.",
        usage=Usage(12, 5, Decimal("0.000071"), "openai/gpt-5-2025-08-07", "OpenAI"),
    )
    model_gateway.script(
        "anthropic/claude-sonnet-4.5",
        output="A bodhisattva.",
        usage=Usage(14, 6, Decimal("0.000132"), "anthropic/claude-4.5-sonnet-20250929", "Amazon Bedrock"),
    )

    started = start_battle(client, user_headers, arena_challenge["id"])

    assert started.status_code == 202, started.text
    assert started.json()["status"] == "generating"
    battle_id = started.json()["id"]

    assert battle_worker.drain() == 1

    battle = read_battle(client, admin_headers, battle_id)
    assert battle["status"] == "ready"
    sides = {
        battle["model_a"]["id"]: (battle["output_a"], battle["usage_a"]),
        battle["model_b"]["id"]: (battle["output_b"], battle["usage_b"]),
    }
    assert sides == {
        "openai/gpt-5": (
            "The bodhisattva.",
            {
                "prompt_tokens": 12,
                "completion_tokens": 5,
                "cost_usd": "0.000071",
                "served_model": "openai/gpt-5-2025-08-07",
                "provider": "OpenAI",
            },
        ),
        "anthropic/claude-sonnet-4.5": (
            "A bodhisattva.",
            {
                "prompt_tokens": 14,
                "completion_tokens": 6,
                "cost_usd": "0.000132",
                "served_model": "anthropic/claude-4.5-sonnet-20250929",
                "provider": "Amazon Bedrock",
            },
        ),
    }


def test_the_starter_sees_input_outputs_and_status_but_no_models_usage_or_error(
    client, pool, arena_challenge, user_headers, battle_worker
):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    response = client.get(f"/arena/battles/{battle_id}", headers=user_headers)

    assert response.status_code == 200, response.text
    battle = response.json()
    assert battle["status"] == "ready"
    assert battle["input_text"] == TEXT
    assert battle["arena_challenge_id"] == arena_challenge["id"]
    assert {battle["output_a"], battle["output_b"]} == {
        f"{model_id} translation of: {TEXT}" for model_id in POOL
    }
    assert battle["model_a"] is None and battle["model_b"] is None
    for leaked in ("usage_a", "usage_b", "error_message", "user_id"):
        assert leaked not in battle
    for model_id, name in POOL.items():
        assert model_id not in response.text.replace(battle["output_a"], "").replace(battle["output_b"], "")
        assert name not in response.text


def test_generation_runs_in_the_worker_not_in_the_request(
    client, pool, arena_challenge, user_headers, model_gateway, battle_worker
):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    assert model_gateway.calls == []
    waiting = read_battle(client, user_headers, battle_id)
    assert waiting["status"] == "generating"
    assert waiting["output_a"] is None and waiting["output_b"] is None

    battle_worker.drain()

    assert read_battle(client, user_headers, battle_id)["status"] == "ready"


def test_both_sides_get_exactly_the_arena_prompt_and_the_input_with_the_same_settings(
    client, pool, arena_challenge, user_headers, model_gateway, battle_worker
):
    text = "  ཨོཾ་མ་ཎི་པདྨེ་ཧཱུྃ།\n"
    start_battle(client, user_headers, arena_challenge["id"], text)

    battle_worker.drain()

    assert sorted(call.model_id for call in model_gateway.calls) == sorted(POOL)
    for call in model_gateway.calls:
        assert call.system == PROMPT
        assert call.user == text
        assert call.settings == GENERATION_SETTINGS


def assert_nothing_stored(client, admin_headers, arena_challenge, battle_queue):
    """No Battle was queued, and none references the Arena Challenge: an
    Arena Challenge with a Battle cannot be deleted."""
    assert battle_queue.tasks.empty()
    deleted = client.delete(f"/arena/challenges/{arena_challenge['id']}", headers=admin_headers)
    assert deleted.status_code == 204, deleted.text


def test_deleting_an_arena_challenge_with_a_battle_is_refused(
    client, pool, arena_challenge, user_headers, admin_headers
):
    start_battle(client, user_headers, arena_challenge["id"])

    response = client.delete(f"/arena/challenges/{arena_challenge['id']}", headers=admin_headers)

    assert response.status_code == 409, response.text
    listed = client.get("/arena/challenges").json()
    assert [c["id"] for c in listed] == [arena_challenge["id"]]


def test_starting_a_battle_signed_out_answers_401(client, pool, arena_challenge, admin_headers, battle_queue):
    response = start_battle(client, {}, arena_challenge["id"])

    assert response.status_code == 401, response.text
    assert_nothing_stored(client, admin_headers, arena_challenge, battle_queue)


@pytest.mark.parametrize("input_text", ["", "   \n ", "ཀ" * 2001])
def test_an_empty_or_over_2000_character_input_answers_400(
    client, pool, arena_challenge, user_headers, admin_headers, battle_queue, input_text
):
    response = start_battle(client, user_headers, arena_challenge["id"], input_text)

    assert response.status_code == 400, response.text
    assert response.json()["detail"]
    assert_nothing_stored(client, admin_headers, arena_challenge, battle_queue)


@pytest.mark.parametrize(
    "arena_challenge_type, refusal",
    [("translation", "Enter a text to translate."), ("question_answer", "Enter a question.")],
)
def test_an_empty_input_is_refused_in_the_arena_challenges_terms(
    client, model_gateway, admin_headers, user_headers, arena_challenge_type, refusal
):
    openrouter_lists(model_gateway, POOL)
    created = create_arena_challenge(client, admin_headers, type=arena_challenge_type)
    assert created.status_code == 201, created.text

    response = start_battle(client, user_headers, created.json()["id"], "  ")

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == refusal


def test_a_question_answer_battle_gives_both_models_the_question_with_the_arena_prompt(
    client, model_gateway, admin_headers, user_headers, battle_worker
):
    openrouter_lists(model_gateway, POOL)
    prompt = "Answer the question in Tibetan."
    question = "བྱང་ཆུབ་སེམས་ནི་ཅི་ཡིན།"
    created = create_arena_challenge(
        client, admin_headers, type="question_answer", target_language="bo", prompt=prompt
    ).json()

    started = start_battle(client, user_headers, created["id"], question)
    assert started.status_code == 202, started.text
    battle_worker.drain()

    battle = client.get(f"/arena/battles/{started.json()['id']}", headers=user_headers).json()
    assert battle["status"] == "ready"
    assert sorted((call.system, call.user) for call in model_gateway.calls) == [
        (prompt, question),
        (prompt, question),
    ]


def test_an_input_of_exactly_2000_characters_is_accepted(client, pool, arena_challenge, user_headers):
    response = start_battle(client, user_headers, arena_challenge["id"], "ཀ" * 2000)

    assert response.status_code == 202, response.text


def test_an_unknown_arena_challenge_answers_404(client, pool, user_headers, battle_queue):
    response = start_battle(client, user_headers, "00000000-0000-0000-0000-000000000000")

    assert response.status_code == 404, response.text
    assert battle_queue.tasks.empty()


def test_a_closed_arena_challenge_answers_409(
    client, pool, arena_challenge, user_headers, admin_headers, battle_queue
):
    client.post(f"/arena/challenges/{arena_challenge['id']}/close", headers=admin_headers)

    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 409, response.text
    assert_nothing_stored(client, admin_headers, arena_challenge, battle_queue)


def test_without_any_inference_provider_key_a_start_answers_503(
    client, pool, arena_challenge, no_inference_provider_configured, user_headers, admin_headers, battle_queue
):
    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 503, response.text
    assert "no inference provider configured" in response.json()["detail"]
    assert_nothing_stored(client, admin_headers, arena_challenge, battle_queue)


@pytest.mark.parametrize(
    "refusal, expected",
    [("signed out", 401), ("unknown Arena Challenge", 404), ("Closed Arena Challenge", 409), ("empty input", 400)],
)
def test_without_the_openrouter_key_earlier_refusals_still_come_first(
    client, pool, arena_challenge, admin_headers, user_headers, no_inference_provider_configured, refusal, expected
):
    if refusal == "Closed Arena Challenge":
        client.post(f"/arena/challenges/{arena_challenge['id']}/close", headers=admin_headers)
    arena_challenge_id = (
        "00000000-0000-0000-0000-000000000000" if refusal == "unknown Arena Challenge" else arena_challenge["id"]
    )

    response = start_battle(
        client,
        {} if refusal == "signed out" else user_headers,
        arena_challenge_id,
        "" if refusal == "empty input" else TEXT,
    )

    assert response.status_code == expected, response.text


def test_with_fewer_than_two_arena_models_in_its_pool_a_start_answers_503(
    client, pool, arena_challenge, user_headers, admin_headers, battle_queue
):
    remove_from_pool(client, admin_headers, arena_challenge["id"], "openai/gpt-5")

    response = start_battle(client, user_headers, arena_challenge["id"])

    assert response.status_code == 503, response.text
    assert "two Arena Models in its Arena Model Pool" in response.json()["detail"]
    assert_nothing_stored(client, admin_headers, arena_challenge, battle_queue)


def test_two_different_arena_models_from_its_own_pool_are_drawn_in_random_order(
    client, pool, model_gateway, arena_challenge, make_user, headers_for, admin_headers
):
    add_to_pool(client, model_gateway, admin_headers, arena_challenge["id"], {"google/gemini-3-pro": "Gemini"})
    remove_from_pool(client, admin_headers, arena_challenge["id"], "google/gemini-3-pro")
    openrouter_lists(model_gateway, {"x-ai/grok-4": "Grok 4"})
    create_arena_challenge(
        client, admin_headers, name="Tibetan to Chinese", model_ids=["google/gemini-3-pro", "x-ai/grok-4"]
    )

    pairs = []
    for _ in range(24):
        battle_id = start_battle(client, headers_for(make_user()), arena_challenge["id"]).json()["id"]
        battle = read_battle(client, admin_headers, battle_id)
        pairs.append((battle["model_a"]["id"], battle["model_b"]["id"]))

    assert set(pairs) == {
        ("openai/gpt-5", "anthropic/claude-sonnet-4.5"),
        ("anthropic/claude-sonnet-4.5", "openai/gpt-5"),
    }


def test_only_the_starter_and_admins_can_read_a_battle(
    client, pool, arena_challenge, make_user, headers_for, admin_headers
):
    starter, someone_else = make_user(), make_user()
    battle_id = start_battle(client, headers_for(starter), arena_challenge["id"]).json()["id"]

    assert client.get(f"/arena/battles/{battle_id}", headers=headers_for(someone_else)).status_code == 404
    assert client.get(f"/arena/battles/{battle_id}").status_code == 401
    assert client.get(f"/arena/battles/{battle_id}", headers=headers_for(starter)).status_code == 200
    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view["user_id"] == starter.id
    assert {admin_view["model_a"]["display_name"], admin_view["model_b"]["display_name"]} == set(POOL.values())


def test_an_unknown_battle_answers_404(client, user_headers):
    response = client.get("/arena/battles/00000000-0000-0000-0000-000000000000", headers=user_headers)

    assert response.status_code == 404, response.text
