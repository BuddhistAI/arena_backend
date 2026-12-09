"""Arena Model Pools: admins manage the Arena Models already in an Arena
Challenge's pool.

They rename Arena Models (one display name, shared by every pool) and remove
them from a pool; Arena Models themselves are never deleted, and nothing
changes unless an admin changes it. OpenRouter is the in-memory
``model_gateway``.
"""

import pytest

from test_arena_challenges import (  # noqa: F401  (arena_challenge, openrouter are fixtures)
    STARTING_POOL,
    arena_challenge,
    create_arena_challenge,
    openrouter,
    openrouter_model,
    pool_of,
)
from test_arena_model_pool import CLAUDE, GEMINI, GPT, add, pool_path


def rename(client, headers, model_id, body):
    return client.patch(f"/arena/models/{model_id}", json=body, headers=headers)


def remove(client, headers, arena_challenge_id, model_id):
    return client.delete(f"{pool_path(arena_challenge_id)}/{model_id}", headers=headers)


def test_an_admin_can_change_an_arena_models_display_name(client, arena_challenge, admin_headers):
    response = rename(client, admin_headers, GPT, {"display_name": "GPT-5"})

    assert response.status_code == 200
    assert response.json()["id"] == GPT
    assert response.json()["display_name"] == "GPT-5"
    assert pool_of(client, admin_headers, arena_challenge["id"])[GPT]["display_name"] == "GPT-5"


def test_users_who_are_not_admins_cannot_rename_an_arena_model(client, arena_challenge, user_headers, admin_headers):
    response = rename(client, user_headers, GPT, {"display_name": "Mine"})

    assert response.status_code == 403
    assert pool_of(client, admin_headers, arena_challenge["id"])[GPT]["display_name"] == STARTING_POOL[GPT]


def test_renaming_a_model_that_is_in_no_pool_answers_404(client, arena_challenge, admin_headers):
    response = rename(client, admin_headers, GEMINI, {"display_name": "Gemini"})

    assert response.status_code == 404
    assert GEMINI in response.json()["detail"]


@pytest.mark.parametrize(
    "body",
    [
        {"display_name": ""},
        {"display_name": "   "},
        {},
        {"display_name": "GPT-5", "enabled": False},  # pool membership replaced the enabled flag
        {"display_name": "GPT-5", "id": "openai/gpt-5.1"},  # the OpenRouter id is the key and never changes
        {"display_name": "GPT-5", "added_by": "auth0|someone-else"},
    ],
)
def test_only_a_non_empty_display_name_can_be_changed(client, arena_challenge, admin_headers, body):
    before = pool_of(client, admin_headers, arena_challenge["id"])

    response = rename(client, admin_headers, GPT, body)

    assert response.status_code == 422
    assert pool_of(client, admin_headers, arena_challenge["id"]) == before


def test_a_display_name_is_stored_without_surrounding_spaces(client, arena_challenge, admin_headers):
    response = rename(client, admin_headers, GPT, {"display_name": "  GPT-5  "})

    assert response.json()["display_name"] == "GPT-5"


def test_renaming_does_not_need_openrouter(client, arena_challenge, openrouter, admin_headers):
    openrouter.fail_next(1, "OpenRouter is down")

    response = rename(client, admin_headers, GPT, {"display_name": "GPT-5"})

    assert response.status_code == 200


def test_an_admin_removes_a_model_from_one_arena_challenges_pool_only(
    client, arena_challenge, openrouter, admin_headers
):
    other = create_arena_challenge(client, admin_headers, name="Tibetan to Chinese", target_language="zh").json()

    response = remove(client, admin_headers, arena_challenge["id"], GPT)

    assert response.status_code == 204, response.text
    assert list(pool_of(client, admin_headers, arena_challenge["id"])) == [CLAUDE]
    assert set(pool_of(client, admin_headers, other["id"])) == {GPT, CLAUDE}


def test_a_removed_model_can_be_added_back(client, arena_challenge, admin_headers):
    remove(client, admin_headers, arena_challenge["id"], GPT)

    response = add(client, admin_headers, arena_challenge["id"], GPT)

    assert response.status_code == 201, response.text
    assert response.json()["display_name"] == STARTING_POOL[GPT]
    assert set(pool_of(client, admin_headers, arena_challenge["id"])) == {GPT, CLAUDE}


def test_removing_a_model_that_is_not_in_the_pool_answers_404(client, arena_challenge, openrouter, admin_headers):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI)]

    response = remove(client, admin_headers, arena_challenge["id"], GEMINI)

    assert response.status_code == 404
    assert GEMINI in response.json()["detail"]


def test_arena_models_themselves_can_never_be_deleted(client, arena_challenge, admin_headers):
    response = client.delete(f"/arena/models/{GPT}", headers=admin_headers)

    assert response.status_code == 405
    remove(client, admin_headers, arena_challenge["id"], GPT)
    assert rename(client, admin_headers, GPT, {"display_name": "GPT-5"}).status_code == 200


def test_deleting_an_arena_challenge_without_battles_deletes_its_pool_but_not_its_models(
    client, arena_challenge, admin_headers
):
    response = client.delete(f"/arena/challenges/{arena_challenge['id']}", headers=admin_headers)

    assert response.status_code == 204, response.text
    assert client.get(pool_path(arena_challenge["id"]), headers=admin_headers).status_code == 404
    assert rename(client, admin_headers, GPT, {"display_name": "GPT-5"}).status_code == 200


def test_the_openrouter_list_reports_the_pools_members_openrouter_no_longer_lists(
    client, arena_challenge, openrouter, admin_headers
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI, "Google: Gemini 3 Pro")]
    add(client, admin_headers, arena_challenge["id"], GEMINI)
    openrouter.models = [openrouter_model(CLAUDE, "Anthropic: Claude Sonnet 4.5")]

    response = client.get(f"{pool_path(arena_challenge['id'])}/openrouter", headers=admin_headers)

    assert response.status_code == 200
    removed = response.json()["removed_by_openrouter"]
    assert [(m["id"], m["display_name"]) for m in removed] == [
        (GEMINI, "Google: Gemini 3 Pro"),
        (GPT, "OpenAI: GPT-5"),
    ]
    assert [m["id"] for m in response.json()["models"]] == [CLAUDE]


def test_the_openrouter_list_reports_only_this_pools_members_openrouter_no_longer_lists(
    client, arena_challenge, openrouter, admin_headers
):
    openrouter.models = openrouter.models + [openrouter_model(GEMINI)]
    other = create_arena_challenge(
        client, admin_headers, name="Tibetan to Chinese", target_language="zh", model_ids=[CLAUDE, GEMINI]
    ).json()
    openrouter.models = [openrouter_model(CLAUDE)]

    removed = client.get(f"{pool_path(other['id'])}/openrouter", headers=admin_headers).json()["removed_by_openrouter"]

    assert [m["id"] for m in removed] == [GEMINI]


def test_nothing_about_a_pool_changes_when_openrouter_drops_or_renames_a_member(
    client, arena_challenge, openrouter, admin_headers
):
    before = pool_of(client, admin_headers, arena_challenge["id"])
    openrouter.models = [openrouter_model(CLAUDE, "Anthropic: Claude Sonnet 4.5 (renamed)")]

    for _ in range(2):
        assert client.get(f"{pool_path(arena_challenge['id'])}/openrouter", headers=admin_headers).status_code == 200

    assert pool_of(client, admin_headers, arena_challenge["id"]) == before
