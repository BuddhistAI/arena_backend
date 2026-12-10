"""Failed Battles: a side that fails or times out cancels the other side and
fails the Battle; a Failed Battle cannot be voted on and does not stop its
starter from starting another; and the worker's sweep fails Battles stuck
generating for more than 10 minutes, e.g. after a server restart.
"""

import logging
import time
from datetime import timedelta

import pytest

from test_arena_challenges import arena_challenge  # noqa: F401
from test_battle_start import pool, read_battle, start_battle  # noqa: F401
from test_battle_vote import vote

FAILING = "openai/gpt-5"
OTHER = "anthropic/claude-sonnet-4.5"


@pytest.mark.parametrize("script", [{"fail": "provider returned 500"}, {"timeout": True}])
def test_a_failing_side_cancels_the_other_sides_call_still_running(
    client, pool, arena_challenge, user_headers, admin_headers, model_gateway, battle_worker, script
):
    model_gateway.script(FAILING, **script)
    model_gateway.script(OTHER, hang=True)
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    battle_worker.drain()

    assert model_gateway.cancelled == [OTHER]
    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view["status"] == "failed"
    assert FAILING in admin_view["error_message"]
    assert OTHER not in admin_view["error_message"]


def test_after_a_failed_battle_its_starter_can_start_another_straight_away(
    client, pool, arena_challenge, user_headers, model_gateway, battle_worker
):
    model_gateway.script(FAILING, fail="provider returned 500")
    failed = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()
    assert read_battle(client, user_headers, failed)["status"] == "failed"

    again = start_battle(client, user_headers, arena_challenge["id"])

    assert again.status_code == 202
    assert again.json()["id"] != failed


@pytest.mark.parametrize("result", ["a", "b", "draw", "both_worst"])
def test_a_failed_battle_cannot_be_voted_on(
    client, pool, arena_challenge, user_headers, model_gateway, battle_worker, result
):
    model_gateway.script(FAILING, fail="provider returned 500")
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    response = vote(client, user_headers, battle_id, result)

    assert response.status_code == 409, response.text
    battle = read_battle(client, user_headers, battle_id)
    assert battle["status"] == "failed"
    assert battle["result"] is None
    assert battle["model_a"] is None and battle["model_b"] is None


def test_the_sweep_fails_battles_generating_for_more_than_10_minutes_and_leaves_younger_ones(
    client, pool, arena_challenge, make_user, headers_for, admin_headers, clock, battle_worker
):
    stuck = start_battle(client, headers_for(make_user()), arena_challenge["id"]).json()["id"]
    clock.advance(timedelta(minutes=5))
    younger = start_battle(client, headers_for(make_user()), arena_challenge["id"]).json()["id"]
    clock.advance(timedelta(minutes=5))

    assert battle_worker.sweep_stuck_battles() == 0
    assert read_battle(client, admin_headers, stuck)["status"] == "generating"

    clock.advance(timedelta(seconds=1))
    assert battle_worker.sweep_stuck_battles() == 1

    swept = read_battle(client, admin_headers, stuck)
    assert swept["status"] == "failed"
    assert "10 minutes" in swept["error_message"]
    assert read_battle(client, admin_headers, younger)["status"] == "generating"


def test_a_swept_battle_stays_failed_when_its_queued_task_comes_up(
    client, pool, arena_challenge, user_headers, admin_headers, clock, model_gateway, battle_worker
):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    clock.advance(timedelta(minutes=11))
    battle_worker.sweep_stuck_battles()

    battle_worker.drain()

    assert read_battle(client, admin_headers, battle_id)["status"] == "failed"
    assert model_gateway.calls == []


def test_without_any_inference_provider_key_the_server_logs_why_and_only_sweeps_stuck_battles(
    client, pool, arena_challenge, user_headers, admin_headers, monkeypatch, caplog
):
    import battle_worker
    from ports import model_gateway

    # Started by the test clock, long before the real clock's now.
    stuck = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ARENA_MODEL_PROVIDERS", raising=False)
    model_gateway._model_gateway_from_env.cache_clear()

    with caplog.at_level(logging.WARNING, logger="battle_worker"):
        battle_worker.start_battle_workers()
    try:
        deadline = time.monotonic() + 5
        while read_battle(client, admin_headers, stuck)["status"] == "generating" and time.monotonic() < deadline:
            time.sleep(0.05)
        workers = list(battle_worker._workers)
    finally:
        battle_worker.stop_battle_workers()

    assert read_battle(client, admin_headers, stuck)["status"] == "failed"
    assert workers == []
    assert "Battle workers not started: no inference provider configured" in caplog.text


def test_a_malformed_provider_config_stops_the_server_at_startup_naming_the_entry(monkeypatch):
    import battle_worker
    from ports import model_gateway
    from ports.provider_config import ProviderConfigError

    monkeypatch.setenv("ARENA_MODEL_PROVIDERS", '[{"name": "Monlam"}]')
    model_gateway._model_gateway_from_env.cache_clear()

    try:
        with pytest.raises(ProviderConfigError, match="provider 1 \\(Monlam\\) has no"):
            battle_worker.start_battle_workers()
    finally:
        battle_worker.stop_battle_workers()
        model_gateway._model_gateway_from_env.cache_clear()
