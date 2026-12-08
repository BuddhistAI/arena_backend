"""Failed Battles: a side that fails or times out cancels the other side and
fails the Battle; a Failed Battle cannot be voted on and does not stop its
starter from starting another; and the worker's sweep fails Battles stuck
generating for more than 10 minutes, e.g. after a server restart.
"""

import pytest

from test_arena_challenges import arena_challenge  # noqa: F401
from test_battle_start import pool, read_battle, start_battle  # noqa: F401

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
