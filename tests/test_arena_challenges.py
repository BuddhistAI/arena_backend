"""Arena Challenges: an admin creates one for a language pair with its Arena
Prompt, and it is Live at once. The admin can rename it, Close it for good, or
delete it while it has no Battles. The Arena Prompt and the languages never
change (ADR 0002). Anyone can list the Live and Closed Arena Challenges."""

import datetime

import pytest

PROMPT = "Translate the Tibetan text into English. Answer with the translation only."


def arena_challenge_fields(**overrides):
    fields = {
        "name": "Tibetan to English",
        "source_language": "bo",
        "target_language": "en",
        "prompt": PROMPT,
    }
    fields.update(overrides)
    return fields


def create_arena_challenge(client, headers, **overrides):
    return client.post("/arena/challenges", json=arena_challenge_fields(**overrides), headers=headers)


@pytest.fixture
def arena_challenge(client, admin_headers):
    """A Live Arena Challenge, as the create endpoint returns it."""
    response = create_arena_challenge(client, admin_headers)
    assert response.status_code == 201, response.text
    return response.json()


def listed(client):
    response = client.get("/arena/challenges")
    assert response.status_code == 200, response.text
    return {challenge["id"]: challenge for challenge in response.json()}


def test_admin_creates_a_live_arena_challenge_with_its_prompt_languages_and_creator(
    client, make_user, headers_for, clock
):
    admin = make_user("admin")
    clock.set(datetime.datetime(2026, 12, 8, 9, 30))

    response = create_arena_challenge(client, headers_for(admin))

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["name"] == "Tibetan to English"
    assert created["source_language"] == "bo"
    assert created["target_language"] == "en"
    assert created["prompt"] == PROMPT
    assert created["status"] == "live"
    assert created["created_by"] == admin.id
    assert created["created_at"] == "2026-12-08T09:30:00"
    assert created["closed_at"] is None
    assert listed(client)[created["id"]] == created


def test_signed_in_non_admin_cannot_create_an_arena_challenge(client, user_headers):
    response = create_arena_challenge(client, user_headers)

    assert response.status_code == 403, response.text
    assert listed(client) == {}


def test_anonymous_visitor_cannot_create_an_arena_challenge(client):
    response = create_arena_challenge(client, {})

    assert response.status_code in (401, 403), response.text
    assert listed(client) == {}


@pytest.mark.parametrize("field", ["name", "source_language", "target_language", "prompt"])
def test_an_arena_challenge_needs_every_field(client, admin_headers, field):
    response = create_arena_challenge(client, admin_headers, **{field: "  " if field != "prompt" else ""})

    assert response.status_code == 422, response.text
    assert listed(client) == {}


def rename(client, headers, challenge_id, body):
    return client.patch(f"/arena/challenges/{challenge_id}", json=body, headers=headers)


def test_admin_renames_an_arena_challenge(client, admin_headers, arena_challenge):
    response = rename(client, admin_headers, arena_challenge["id"], {"name": "Tibetan → English"})

    assert response.status_code == 200, response.text
    assert response.json() == {**arena_challenge, "name": "Tibetan → English"}
    assert listed(client)[arena_challenge["id"]]["name"] == "Tibetan → English"


@pytest.mark.parametrize(
    "change",
    [
        {"prompt": "Translate into French."},
        {"source_language": "sa"},
        {"target_language": "zh"},
        {"status": "live"},
        {"name": "Renamed", "prompt": "Translate into French."},
    ],
)
def test_the_prompt_languages_and_status_cannot_be_changed(client, admin_headers, arena_challenge, change):
    response = rename(client, admin_headers, arena_challenge["id"], change)

    assert response.status_code == 422, response.text
    assert listed(client)[arena_challenge["id"]] == arena_challenge


def test_signed_in_non_admin_cannot_rename(client, user_headers, arena_challenge):
    response = rename(client, user_headers, arena_challenge["id"], {"name": "Renamed"})

    assert response.status_code == 403, response.text
    assert listed(client)[arena_challenge["id"]] == arena_challenge


def test_renaming_an_unknown_arena_challenge_answers_404(client, admin_headers):
    response = rename(client, admin_headers, "00000000-0000-0000-0000-000000000000", {"name": "Renamed"})

    assert response.status_code == 404, response.text


def close(client, headers, challenge_id):
    return client.post(f"/arena/challenges/{challenge_id}/close", headers=headers)


def test_admin_closes_an_arena_challenge_and_it_stays_listed_as_closed(
    client, admin_headers, arena_challenge, clock
):
    clock.set(datetime.datetime(2026, 12, 20, 18, 0))

    response = close(client, admin_headers, arena_challenge["id"])

    assert response.status_code == 200, response.text
    closed = {**arena_challenge, "status": "closed", "closed_at": "2026-12-20T18:00:00"}
    assert response.json() == closed
    assert listed(client)[arena_challenge["id"]] == closed


def test_closing_is_final(client, admin_headers, arena_challenge, clock):
    clock.set(datetime.datetime(2026, 12, 20, 18, 0))
    close(client, admin_headers, arena_challenge["id"])
    clock.advance(datetime.timedelta(days=1))

    closing_again = close(client, admin_headers, arena_challenge["id"])
    reopening = rename(client, admin_headers, arena_challenge["id"], {"status": "live"})

    assert closing_again.status_code == 409, closing_again.text
    assert reopening.status_code == 422, reopening.text
    after = listed(client)[arena_challenge["id"]]
    assert after["status"] == "closed"
    assert after["closed_at"] == "2026-12-20T18:00:00"


def test_a_closed_arena_challenge_can_still_be_renamed(client, admin_headers, arena_challenge):
    close(client, admin_headers, arena_challenge["id"])

    response = rename(client, admin_headers, arena_challenge["id"], {"name": "Tibetan to English (2026)"})

    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Tibetan to English (2026)"
    assert response.json()["status"] == "closed"


def test_signed_in_non_admin_cannot_close(client, user_headers, arena_challenge):
    response = close(client, user_headers, arena_challenge["id"])

    assert response.status_code == 403, response.text
    assert listed(client)[arena_challenge["id"]]["status"] == "live"


def test_closing_an_unknown_arena_challenge_answers_404(client, admin_headers):
    response = close(client, admin_headers, "00000000-0000-0000-0000-000000000000")

    assert response.status_code == 404, response.text


def delete(client, headers, challenge_id):
    return client.delete(f"/arena/challenges/{challenge_id}", headers=headers)


def test_admin_deletes_an_arena_challenge_without_battles(client, admin_headers, arena_challenge):
    response = delete(client, admin_headers, arena_challenge["id"])

    assert response.status_code == 204, response.text
    assert listed(client) == {}


def test_signed_in_non_admin_cannot_delete(client, user_headers, arena_challenge):
    response = delete(client, user_headers, arena_challenge["id"])

    assert response.status_code == 403, response.text
    assert arena_challenge["id"] in listed(client)


def test_deleting_an_unknown_arena_challenge_answers_404(client, admin_headers):
    response = delete(client, admin_headers, "00000000-0000-0000-0000-000000000000")

    assert response.status_code == 404, response.text


def test_the_template_arenas_challenges_keep_working_beside_the_new_ones(
    client, db, admin_headers, arena_challenge
):
    from models import TextCategory

    text_category = TextCategory(name="Sutra")
    db.add(text_category)
    db.commit()
    old = client.post(
        "/arena/challenge",
        json={
            "text_category_id": text_category.id,
            "challenge_name": "Translate the Heart Sutra",
            "from_language": "bo",
            "to_language": "en",
        },
        headers=admin_headers,
    )
    assert old.status_code == 201, old.text

    old_list = client.get("/arena/challenge")
    old_read = client.get(f"/arena/challenge/{old.json()['id']}")

    assert old_list.status_code == 200, old_list.text
    assert [item["challenge_name"] for item in old_list.json()["items"]] == ["Translate the Heart Sutra"]
    assert old_read.status_code == 200, old_read.text
    assert list(listed(client)) == [arena_challenge["id"]]
