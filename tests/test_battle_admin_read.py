"""Battles are private to their starter and admins. An admin reads any
Battle with everything about it (models, usage, evaluator) whatever its
status; nobody can list or browse Battles.

OpenRouter is the in-memory ``model_gateway``.
"""

from decimal import Decimal

from ports.model_gateway import Usage
from test_arena_challenges import arena_challenge  # noqa: F401
from test_battle_start import POOL, TEXT, pool, start_battle  # noqa: F401


def test_an_admin_reads_a_battle_with_its_input_outputs_models_status_and_usage(
    client, pool, arena_challenge, make_user, headers_for, admin_headers, model_gateway, battle_worker
):
    starter = make_user()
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
    battle_id = start_battle(client, headers_for(starter), arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    response = client.get(f"/arena/battles/{battle_id}", headers=admin_headers)

    assert response.status_code == 200, response.text
    battle = response.json()
    assert battle["id"] == battle_id
    assert battle["user_id"] == starter.id
    assert battle["arena_challenge_id"] == arena_challenge["id"]
    assert battle["input_text"] == TEXT
    assert battle["status"] == "ready"
    assert battle["result"] is None
    assert battle["error_message"] is None
    sides = {
        battle["model_a"]["id"]: (battle["model_a"]["display_name"], battle["output_a"], battle["usage_a"]),
        battle["model_b"]["id"]: (battle["model_b"]["display_name"], battle["output_b"], battle["usage_b"]),
    }
    assert sides == {
        "openai/gpt-5": (
            POOL["openai/gpt-5"],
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
            POOL["anthropic/claude-sonnet-4.5"],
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


def test_an_admin_reads_any_battle_with_its_models_whatever_its_status(
    client, pool, arena_challenge, make_user, headers_for, admin_headers, model_gateway, battle_worker
):
    failed_id = start_battle(client, headers_for(make_user()), arena_challenge["id"]).json()["id"]
    model_gateway.script("openai/gpt-5", fail="provider returned 500")
    battle_worker.drain()
    generating_id = start_battle(client, headers_for(make_user()), arena_challenge["id"]).json()["id"]

    for battle_id, expected_status in ((generating_id, "generating"), (failed_id, "failed")):
        response = client.get(f"/arena/battles/{battle_id}", headers=admin_headers)
        assert response.status_code == 200, response.text
        battle = response.json()
        assert battle["status"] == expected_status
        assert {battle["model_a"]["id"], battle["model_b"]["id"]} == set(POOL)
        assert {battle["model_a"]["display_name"], battle["model_b"]["display_name"]} == set(POOL.values())


def test_someone_elses_battle_is_refused_exactly_like_one_that_does_not_exist(
    client, pool, arena_challenge, make_user, headers_for, battle_worker
):
    starter, someone_else = make_user(), make_user()
    battle_id = start_battle(client, headers_for(starter), arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    refused = client.get(f"/arena/battles/{battle_id}", headers=headers_for(someone_else))
    unknown = client.get("/arena/battles/00000000-0000-0000-0000-000000000000", headers=headers_for(someone_else))

    assert refused.status_code == unknown.status_code == 404
    assert refused.json() == unknown.json()
    for secret in (TEXT, starter.id, *POOL, *POOL.values()):
        assert secret not in refused.text


def test_there_is_no_way_to_list_battles(client, pool, arena_challenge, user_headers, admin_headers):
    start_battle(client, user_headers, arena_challenge["id"])

    for headers in ({}, user_headers, admin_headers):
        for path in ("/arena/battles", f"/arena/challenges/{arena_challenge['id']}/battles"):
            response = client.get(path, headers=headers)
            assert response.status_code in (401, 403, 404, 405), response.text
            assert TEXT not in response.text


def test_an_admin_sees_each_battles_evaluator_by_name(
    client, pool, arena_challenge, make_user, headers_for, admin_headers, db
):
    named, unnamed = make_user(name="pema"), make_user(name="dawa")
    named.first_name, named.last_name = "Pema", "Lhamo"
    db.commit()
    ids = {
        user.id: start_battle(client, headers_for(user), arena_challenge["id"]).json()["id"]
        for user in (named, unnamed)
    }

    names = {
        user_id: client.get(f"/arena/battles/{battle_id}", headers=admin_headers).json()["evaluator_name"]
        for user_id, battle_id in ids.items()
    }

    assert names == {named.id: "Pema Lhamo", unnamed.id: "dawa"}


def test_a_battle_read_by_its_starter_does_not_carry_the_evaluator_name(
    client, pool, arena_challenge, user_headers
):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    battle = client.get(f"/arena/battles/{battle_id}", headers=user_headers).json()

    assert "evaluator_name" not in battle
