"""The Battle generation worker runs both sides of a Battle at the same time
and finishes it ``ready`` or ``failed``; one Battle going wrong never stops
it from generating the next.

Cancelling the other side when one fails, and the stuck-Battle sweep, are
in ``test_failed_battles.py``.
"""

import threading

import pytest

from battle_worker import BattleWorker
from ports.model_gateway import InMemoryModelGateway
from test_arena_challenges import arena_challenge  # noqa: F401
from test_battle_start import pool, read_battle, start_battle  # noqa: F401


class BarrierGateway(InMemoryModelGateway):
    """Answers only once two calls are in flight together, so it breaks if
    the sides run one after the other."""

    def __init__(self) -> None:
        super().__init__()
        self.barrier = threading.Barrier(2, timeout=2)

    def complete(self, *args, **kwargs):
        self.barrier.wait()
        return super().complete(*args, **kwargs)


class CrashingGateway(InMemoryModelGateway):
    """Raises something no gateway should, for one input text."""

    CRASH = "crash"

    def complete(self, model_id, system, user, settings, cancel=None):
        if user == self.CRASH:
            raise RuntimeError("a bug, not a gateway error")
        return super().complete(model_id, system, user, settings, cancel)


def test_both_sides_are_generated_at_the_same_time(
    client, pool, arena_challenge, user_headers, admin_headers, battle_queue
):
    import database

    gateway = BarrierGateway()
    worker = BattleWorker(battle_queue=battle_queue, session_factory=database.SessionLocal, gateway=gateway)
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    worker.drain()

    assert not gateway.barrier.broken
    assert read_battle(client, admin_headers, battle_id)["status"] == "ready"


@pytest.mark.parametrize("script", [{"fail": "provider returned 500"}, {"timeout": True}])
def test_a_side_that_fails_fails_the_battle_with_an_error_only_admins_see(
    client, pool, arena_challenge, user_headers, admin_headers, model_gateway, battle_worker, script
):
    model_gateway.script("openai/gpt-5", **script)
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    battle_worker.drain()

    admin_view = read_battle(client, admin_headers, battle_id)
    assert admin_view["status"] == "failed"
    assert "openai/gpt-5" in admin_view["error_message"]
    starter_view = read_battle(client, user_headers, battle_id)
    assert starter_view["status"] == "failed"
    assert starter_view["output_a"] is None and starter_view["output_b"] is None
    assert starter_view["model_a"] is None and starter_view["model_b"] is None
    assert "error_message" not in starter_view


def test_a_battle_that_breaks_the_worker_fails_and_the_next_one_is_still_generated(
    client, pool, arena_challenge, make_user, headers_for, admin_headers, battle_queue
):
    import database

    worker = BattleWorker(
        battle_queue=battle_queue, session_factory=database.SessionLocal, gateway=CrashingGateway()
    )
    crashing = start_battle(client, headers_for(make_user()), arena_challenge["id"], CrashingGateway.CRASH)
    fine = start_battle(client, headers_for(make_user()), arena_challenge["id"], "བྱང་ཆུབ།")

    assert worker.drain() == 2

    crashed = read_battle(client, admin_headers, crashing.json()["id"])
    assert crashed["status"] == "failed"
    assert "a bug, not a gateway error" in crashed["error_message"]
    assert read_battle(client, admin_headers, fine.json()["id"])["status"] == "ready"
