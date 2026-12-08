"""Limits of the Zero-shot Arena that operators set through the environment."""

import os

DEFAULT_DAILY_BATTLE_LIMIT = 10


def arena_daily_battle_limit() -> int:
    """How many Battles a user may start per UTC day (``ARENA_DAILY_BATTLE_LIMIT``,
    default 10). A FastAPI dependency, read on each request, so tests can
    override it."""
    return int(os.getenv("ARENA_DAILY_BATTLE_LIMIT") or DEFAULT_DAILY_BATTLE_LIMIT)
