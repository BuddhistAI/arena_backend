"""Opt-in human settings are stable, auditable and absent from blind views."""
import copy
import json
import uuid

import pytest

from models.battle import Battle
from ports.model_gateway import GENERATION_SETTINGS
from ports.openrouter_model_gateway import _chat_completion_request
from service.human_generation import snapshot, from_snapshot
from arena_setup import create_arena_challenge, openrouter_lists, arena_challenge  # noqa: F401
from test_battle_start import read_battle, start_battle

HY4 = "tencent/hy4"
DOUBAO = "bytedance-seed/seed-2-1-turbo"
OVERRIDES = {HY4: {"reasoning_effort": "none", "reasoning_enabled": False},
             DOUBAO: {"reasoning_effort": None, "reasoning_enabled": False}}


@pytest.fixture
def human_arena(client, admin_headers, model_gateway):
    openrouter_lists(model_gateway, {HY4: "HY4", DOUBAO: "Doubao"})
    created = create_arena_challenge(client, admin_headers, type="question_answer", source_language="en", target_language="en",
                                     model_ids=[HY4, DOUBAO], prompt="Answer this Buddhist question carefully.")
    assert created.status_code == 201, created.text
    return created.json()


def configure(monkeypatch):
    monkeypatch.setenv("ARENA_HUMAN_MAX_TOKENS", "8192")
    monkeypatch.setenv("ARENA_HUMAN_REASONING_OVERRIDES", json.dumps(OVERRIDES))


def test_default_and_unaffected_model_settings_remain_explicit():
    legacy = snapshot({"a": HY4, "b": DOUBAO}, environ={})
    assert from_snapshot(legacy, "a") == from_snapshot(legacy, "b") == GENERATION_SETTINGS
    assert from_snapshot(None, "a") == GENERATION_SETTINGS
    configured = snapshot({"a": HY4, "b": "unmodified/model"}, environ={
        "ARENA_HUMAN_MAX_TOKENS": "8192", "ARENA_HUMAN_REASONING_OVERRIDES": json.dumps(OVERRIDES)})
    assert configured["a"]["reasoning_effort"] == "none" and configured["a"]["reasoning_enabled"] is False
    assert configured["b"] == {"temperature": 0, "max_tokens": 8192, "exclude_reasoning": True,
                               "reasoning_effort": None, "reasoning_enabled": None}


def test_battle_uses_saved_per_model_settings_and_only_admins_see_them(client, user_headers, admin_headers, human_arena, model_gateway, battle_worker, db, monkeypatch):
    configure(monkeypatch)
    response = start_battle(client, user_headers, human_arena["id"], "What is dependent origination?")
    assert response.status_code == 202, response.text
    identifier = response.json()["id"]
    row = db.get(Battle, uuid.UUID(identifier))
    saved = copy.deepcopy(row.generation_settings)
    assert model_gateway.calls == []
    monkeypatch.setenv("ARENA_HUMAN_MAX_TOKENS", "256")
    monkeypatch.setenv("ARENA_HUMAN_REASONING_OVERRIDES", "invalid after queueing")
    assert battle_worker.drain() == 1
    admin = read_battle(client, admin_headers, identifier)
    assert admin["status"] == "ready" and admin["generation_settings"] == saved
    starter = read_battle(client, user_headers, identifier)
    assert starter["model_a"] is None and starter["model_b"] is None
    assert "generation_settings" not in starter
    assert len(model_gateway.calls) == 2
    for call in model_gateway.calls:
        side = "a" if call.model_id == row.model_a else "b"
        assert call.settings == from_snapshot(saved, side)
        assert call.settings.max_tokens == 8192
        payload = _chat_completion_request(call.model_id, call.system, call.user, call.settings)
        expected = {"exclude": True, "enabled": False}
        if call.model_id == HY4:
            expected["effort"] = "none"
        assert payload["reasoning"] == expected
        assert "provider" not in payload  # Human pricing policy was not changed.


@pytest.mark.parametrize("name,value", [
    ("ARENA_HUMAN_MAX_TOKENS", "255"), ("ARENA_HUMAN_MAX_TOKENS", "16385"),
    ("ARENA_HUMAN_MAX_TOKENS", "8192.5"), ("ARENA_HUMAN_MAX_TOKENS", "unlimited"),
    ("ARENA_HUMAN_REASONING_OVERRIDES", "not JSON"), ("ARENA_HUMAN_REASONING_OVERRIDES", "[]"),
    ("ARENA_HUMAN_REASONING_OVERRIDES", '{"tencent/hy4":{"temperature":1}}'),
    ("ARENA_HUMAN_REASONING_OVERRIDES", '{"tencent/hy4":{"reasoning_effort":"unlimited"}}'),
    ("ARENA_HUMAN_REASONING_OVERRIDES", '{"tencent/hy4":{"reasoning_enabled":"false"}}'),
])
def test_invalid_operator_config_refuses_before_queue_or_inference(client, user_headers, human_arena, model_gateway, battle_queue, db, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    response = start_battle(client, user_headers, human_arena["id"], "What is dependent origination?")
    assert response.status_code == 503 and name in response.text
    assert db.query(Battle).count() == 0 and battle_queue.tasks.empty() and model_gateway.calls == []


def test_legacy_battle_without_snapshot_keeps_legacy_settings(client, user_headers, admin_headers, arena_challenge, model_gateway, battle_worker, db, monkeypatch):
    response = start_battle(client, user_headers, arena_challenge["id"])
    identifier = response.json()["id"]
    row = db.get(Battle, uuid.UUID(identifier))
    row.generation_settings = None
    db.commit()
    configure(monkeypatch)
    assert battle_worker.drain() == 1
    assert all(call.settings == GENERATION_SETTINGS for call in model_gateway.calls)
    assert read_battle(client, admin_headers, identifier)["generation_settings"] is None


def test_human_overrides_do_not_change_translation_helper_settings(model_gateway, monkeypatch):
    from service.translation import translate, TRANSLATION_SETTINGS
    configure(monkeypatch)
    translate(model_gateway, HY4, "Translate this.", "A short question.")
    assert model_gateway.calls[0].settings == TRANSLATION_SETTINGS
