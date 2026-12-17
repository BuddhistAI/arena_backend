"""Response notes: an evaluator selects words in Response A or B and comments
on them. Notes are added and deleted only before the Vote or the Skip; their
comment can be updated afterwards too, and admins still see the earlier one.
"""

import datetime
import uuid

import pytest

from test_arena_challenges import arena_challenge, openrouter  # noqa: F401  (fixtures)
from test_arena_questions import add_questions, start_preset_battle
from test_battle_skip_and_note import skip, vote
from test_battle_start import read_battle, start_battle


@pytest.fixture
def battle(client, arena_challenge, user_headers, battle_worker):
    """The user's ready Battle."""
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()
    return read_battle(client, user_headers, battle_id)


def notes_path(battle_id, note_id=None):
    return f"/arena/battles/{battle_id}/notes" + (f"/{note_id}" if note_id else "")


def add(client, headers, battle_id, **changes):
    body = {"side": "a", "version": "original", "start_offset": 0, "end_offset": 4, "comment": "Wrong term."}
    return client.post(notes_path(battle_id), json={**body, **changes}, headers=headers)


def update(client, headers, battle_id, note_id, comment):
    return client.patch(notes_path(battle_id, note_id), json={"comment": comment}, headers=headers)


def test_a_note_keeps_the_selected_words_and_comes_back_with_the_battle(client, user_headers, battle):
    response = add(client, user_headers, battle["id"], side="b", start_offset=2, end_offset=7, comment="  Good.  ")

    assert response.status_code == 201, response.text
    note = response.json()
    assert note["quote"] == battle["output_b"][2:7]
    assert note["comment"] == "Good."
    assert note["edited_after_battle"] is False
    assert read_battle(client, user_headers, battle["id"])["response_notes"] == [note]
    assert client.get("/arena/battles/open", headers=user_headers).json()["response_notes"] == [note]


def test_notes_are_listed_by_response_and_position(client, user_headers, battle):
    for side, start in (("b", 0), ("a", 5), ("a", 1)):
        assert add(client, user_headers, battle["id"], side=side, start_offset=start, end_offset=start + 2).status_code == 201

    notes = read_battle(client, user_headers, battle["id"])["response_notes"]

    assert [(n["side"], n["start_offset"]) for n in notes] == [("a", 1), ("a", 5), ("b", 0)]


def test_a_single_tibetan_character_can_be_noted_after_an_emoji(client, db, user_headers, battle):
    """Offsets count Unicode characters, so an emoji is one."""
    from models import Battle

    db.get(Battle, uuid.UUID(battle["id"])).output_a = "🙏 རྒྱུ་མེད།"
    db.commit()

    note = add(client, user_headers, battle["id"], start_offset=2, end_offset=6).json()

    assert note["quote"] == "རྒྱུ"


def test_a_note_can_point_into_the_translated_response(
    client, arena_challenge, admin_headers, user_headers, battle_worker
):
    add_questions(client, admin_headers, arena_challenge["id"], ["སྟོང་པ་ཉིད་ཀྱི་དོན་ཅི།"])
    battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()
    translated = read_battle(client, user_headers, battle_id)["output_a_translated"]

    note = add(client, user_headers, battle_id, version="translated", start_offset=3, end_offset=9).json()

    assert (note["version"], note["quote"]) == ("translated", translated[3:9])


def test_a_response_without_a_translation_has_no_translated_words(client, user_headers, battle):
    assert add(client, user_headers, battle["id"], version="translated").status_code == 400


def test_a_range_outside_the_response_or_of_only_spaces_is_refused(client, db, user_headers, battle):
    from models import Battle

    db.get(Battle, uuid.UUID(battle["id"])).output_a = "One   two"
    db.commit()

    assert add(client, user_headers, battle["id"], start_offset=0, end_offset=10).status_code == 400
    assert add(client, user_headers, battle["id"], start_offset=4, end_offset=4).status_code == 400
    assert add(client, user_headers, battle["id"], start_offset=3, end_offset=6).status_code == 400
    assert add(client, user_headers, battle["id"], start_offset=-1).status_code == 422
    assert add(client, user_headers, battle["id"], end_offset=2**40).status_code == 422
    assert read_battle(client, user_headers, battle["id"])["response_notes"] == []


@pytest.mark.parametrize("comment", ["", "   ", "x" * 2001])
def test_a_comment_is_1_to_2000_characters(client, user_headers, battle, comment):
    note_id = add(client, user_headers, battle["id"]).json()["id"]

    assert add(client, user_headers, battle["id"], comment=comment).status_code == 422
    assert update(client, user_headers, battle["id"], note_id, comment).status_code == 422


def test_before_the_vote_a_note_can_be_updated_and_deleted(client, clock, user_headers, admin_headers, battle):
    note = add(client, user_headers, battle["id"]).json()
    clock.advance(datetime.timedelta(minutes=5))

    updated = update(client, user_headers, battle["id"], note["id"], "Better term: emptiness.").json()

    assert updated["comment"] == "Better term: emptiness."
    assert updated["quote"] == note["quote"]
    assert updated["updated_at"] > note["updated_at"]
    assert updated["edited_after_battle"] is False
    assert read_battle(client, admin_headers, battle["id"])["response_notes"][0]["comment_before_edit"] is None
    assert client.delete(notes_path(battle["id"], note["id"]), headers=user_headers).status_code == 204
    assert read_battle(client, user_headers, battle["id"])["response_notes"] == []


@pytest.mark.parametrize("close", [lambda *a: vote(*a, {"result": "a"}), skip])
def test_after_the_vote_or_the_skip_only_the_comment_can_change_and_admins_see_the_earlier_one(
    client, user_headers, admin_headers, battle, close
):
    note_id = add(client, user_headers, battle["id"], comment="Blind opinion.").json()["id"]
    assert close(client, user_headers, battle["id"]).json()["response_notes"][0]["id"] == note_id

    assert add(client, user_headers, battle["id"]).status_code == 409
    assert client.delete(notes_path(battle["id"], note_id), headers=user_headers).status_code == 409
    unchanged = update(client, user_headers, battle["id"], note_id, "Blind opinion.").json()
    assert unchanged["edited_after_battle"] is False
    update(client, user_headers, battle["id"], note_id, "Second thought.")
    last = update(client, user_headers, battle["id"], note_id, "Third thought.").json()

    assert (last["comment"], last["edited_after_battle"]) == ("Third thought.", True)
    assert "comment_before_edit" not in last
    seen = read_battle(client, admin_headers, battle["id"])["response_notes"][0]
    assert (seen["comment"], seen["comment_before_edit"]) == ("Third thought.", "Blind opinion.")


def test_notes_wait_for_the_battle_to_be_ready(client, arena_challenge, user_headers):
    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    assert add(client, user_headers, battle_id).status_code == 409


def test_only_the_starter_writes_notes(client, make_user, headers_for, user_headers, admin_headers, battle):
    note_id = add(client, user_headers, battle["id"]).json()["id"]
    stranger = headers_for(make_user())

    for headers, refused in ((admin_headers, 403), (stranger, 404)):
        assert add(client, headers, battle["id"]).status_code == refused
        assert update(client, headers, battle["id"], note_id, "Mine now.").status_code == refused
        assert client.delete(notes_path(battle["id"], note_id), headers=headers).status_code == refused
    assert add(client, {}, battle["id"]).status_code == 401


def test_a_note_is_only_found_on_its_own_battle(client, arena_challenge, user_headers, battle_worker, battle):
    note_id = add(client, user_headers, battle["id"]).json()["id"]
    vote(client, user_headers, battle["id"], {"result": "a"})
    other = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    assert update(client, user_headers, other, note_id, "Moved.").status_code == 404
    assert client.delete(notes_path(other, note_id), headers=user_headers).status_code == 404


def test_the_admin_battle_list_has_the_notes(client, arena_challenge, user_headers, admin_headers, battle):
    note_id = add(client, user_headers, battle["id"]).json()["id"]

    listed = client.get(f"/arena/challenges/{arena_challenge['id']}/battles", headers=admin_headers).json()

    assert [note["id"] for note in listed[0]["response_notes"]] == [note_id]
