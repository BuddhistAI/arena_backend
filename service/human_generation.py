"""Opt-in operator settings for human battles, saved before queue admission.

This is separate from AI voting and translation helpers. Unconfigured human
battles retain the original 4,096-token, model-default reasoning behavior.
"""
import json
import os
from dataclasses import replace

from fastapi import HTTPException

from ports.model_gateway import GENERATION_SETTINGS, GenerationSettings

EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
FIELDS = ("temperature", "max_tokens", "exclude_reasoning", "reasoning_effort", "reasoning_enabled")


def snapshot(models, *, environ=None):
    """Return effective per-side settings; no provider or database is contacted."""
    environ = os.environ if environ is None else environ
    try:
        raw_cap = environ.get("ARENA_HUMAN_MAX_TOKENS", "").strip()
        cap = int(raw_cap) if raw_cap else GENERATION_SETTINGS.max_tokens
        if not 256 <= cap <= 16384:
            raise ValueError()
    except ValueError:
        raise HTTPException(503, "ARENA_HUMAN_MAX_TOKENS must be an integer between 256 and 16384, or unset for the legacy default.") from None
    try:
        overrides = json.loads(environ.get("ARENA_HUMAN_REASONING_OVERRIDES", "") or "{}")
        if not isinstance(overrides, dict) or len(overrides) > 100:
            raise ValueError()
        for model, values in overrides.items():
            if not isinstance(model, str) or not model or len(model) > 200 or not isinstance(values, dict):
                raise ValueError()
            if set(values) - {"reasoning_effort", "reasoning_enabled"}:
                raise ValueError()
            effort = values.get("reasoning_effort")
            if effort is not None and (not isinstance(effort, str) or effort not in EFFORTS):
                raise ValueError()
            if "reasoning_enabled" in values and type(values["reasoning_enabled"]) is not bool:
                raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(503, "ARENA_HUMAN_REASONING_OVERRIDES must map model IDs to reasoning_effort (none, minimal, low, medium, high, xhigh, max or null) and/or boolean reasoning_enabled only.") from None
    base = replace(GENERATION_SETTINGS, max_tokens=cap)
    result = {}
    for side, model in models.items():
        effective = replace(base, **overrides.get(model, {}))
        result[side] = {name: getattr(effective, name) for name in FIELDS}
    return result


def from_snapshot(saved, side):
    # Existing rows do not acquire today's operator settings retroactively.
    return GENERATION_SETTINGS if saved is None else GenerationSettings(**saved[side])
