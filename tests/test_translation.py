"""Translation: preset questions are translated into English right after
upload, and the models are given the English version; their answers are
translated back for the evaluators.

The in-memory ``model_gateway`` translates by answering
``"<model> translation of: <text>"`` unless scripted otherwise.
"""

import pytest

from service.translation import ANSWER_IN_ENGLISH, ANSWER_PROMPT, DEFAULT_TRANSLATION_MODEL, QUESTION_PROMPT
from test_arena_challenges import arena_challenge, openrouter  # noqa: F401  (fixtures)
from test_arena_questions import QUESTIONS, add_questions, questions_of, questions_path, start_preset_battle
from test_battle_start import read_battle

TRANSLATOR = DEFAULT_TRANSLATION_MODEL


@pytest.fixture(autouse=True)
def default_translator(monkeypatch):
    monkeypatch.delenv("ARENA_TRANSLATION_MODEL", raising=False)


def english(text):
    return f"{TRANSLATOR} translation of: {text}"


def translate_missing(client, headers, arena_challenge_id):
    return client.post(f"{questions_path(arena_challenge_id)}/translate", headers=headers)


def set_english(client, headers, arena_challenge_id, question_id, text_en):
    return client.patch(
        f"{questions_path(arena_challenge_id)}/{question_id}", json={"text_en": text_en}, headers=headers
    )


def test_uploaded_questions_are_translated_into_english(client, arena_challenge, admin_headers, model_gateway):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS)

    questions = questions_of(client, admin_headers, arena_challenge["id"])

    assert [q["text"] for q in questions] == QUESTIONS
    assert [q["text_en"] for q in questions] == [english(text) for text in QUESTIONS]
    assert {q["translated_by"] for q in questions} == {TRANSLATOR}
    translations = [call for call in model_gateway.calls if call.model_id == TRANSLATOR]
    assert len(translations) == len(QUESTIONS)  # one call per question
    assert {call.system for call in translations} == {QUESTION_PROMPT}


def test_the_translation_model_is_a_setting(client, arena_challenge, admin_headers, monkeypatch):
    monkeypatch.setenv("ARENA_TRANSLATION_MODEL", "anthropic/claude-opus-5.5")

    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])

    question = questions_of(client, admin_headers, arena_challenge["id"])[0]
    assert question["translated_by"] == "anthropic/claude-opus-5.5"


def test_a_failed_translation_is_kept_and_translate_missing_retries_it(
    client, arena_challenge, admin_headers, model_gateway
):
    model_gateway.script(TRANSLATOR, fail="overloaded")
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:2])
    failed = questions_of(client, admin_headers, arena_challenge["id"])
    assert [q["text_en"] for q in failed] == [None, None]
    assert all("overloaded" in q["translation_error"] for q in failed)

    model_gateway.script(TRANSLATOR, output="What is emptiness?")
    response = translate_missing(client, admin_headers, arena_challenge["id"])

    assert response.status_code == 202, response.text
    assert response.json() == {"translating": 2}
    retried = questions_of(client, admin_headers, arena_challenge["id"])
    assert [q["text_en"] for q in retried] == ["What is emptiness?"] * 2
    assert [q["translation_error"] for q in retried] == [None, None]


def test_translate_missing_leaves_translated_questions_alone(client, arena_challenge, admin_headers):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])

    assert translate_missing(client, admin_headers, arena_challenge["id"]).json() == {"translating": 0}


def test_an_admin_corrects_the_english(client, arena_challenge, admin_headers, user_headers):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    question = questions_of(client, admin_headers, arena_challenge["id"])[0]

    response = set_english(client, admin_headers, arena_challenge["id"], question["id"], "  What is emptiness?  ")

    assert response.status_code == 200, response.text
    assert response.json()["text_en"] == "What is emptiness?"
    assert response.json()["translated_by"] == "admin"
    battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    assert read_battle(client, user_headers, battle_id)["input_text"] == "What is emptiness?"


def test_only_admins_correct_the_english_and_never_to_nothing(client, arena_challenge, admin_headers, user_headers):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    question_id = questions_of(client, admin_headers, arena_challenge["id"])[0]["id"]

    assert set_english(client, user_headers, arena_challenge["id"], question_id, "x").status_code == 403
    assert set_english(client, admin_headers, arena_challenge["id"], question_id, "   ").status_code == 400
    assert set_english(client, admin_headers, arena_challenge["id"], question_id, "x" * 2001).status_code == 400


def test_models_get_the_english_question_and_are_told_to_answer_in_english(
    client, arena_challenge, admin_headers, user_headers, battle_worker, model_gateway
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    battle_worker.drain()

    battle = read_battle(client, user_headers, battle_id)
    assert battle["source_text"] == QUESTIONS[0]
    assert battle["input_text"] == english(QUESTIONS[0])
    sides = [call for call in model_gateway.calls if call.model_id != TRANSLATOR]
    assert len(sides) == 2
    assert all(call.user == english(QUESTIONS[0]) for call in sides)
    assert all(call.system.endswith(ANSWER_IN_ENGLISH) for call in sides)


def test_both_answers_are_translated_back_by_the_same_model(
    client, arena_challenge, admin_headers, user_headers, battle_worker, model_gateway
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]

    battle_worker.drain()

    battle = read_battle(client, user_headers, battle_id)
    assert battle["status"] == "ready"
    assert battle["output_translation"] == "done"
    assert battle["output_a_translated"] == f"{TRANSLATOR} translation of: {battle['output_a']}"
    assert battle["output_b_translated"] == f"{TRANSLATOR} translation of: {battle['output_b']}"
    assert battle["model_a"] is None  # still blind
    back = [call for call in model_gateway.calls if call.system == ANSWER_PROMPT]
    assert {call.model_id for call in back} == {TRANSLATOR}
    assert len(back) == 2


def test_a_failed_answer_translation_still_lets_the_evaluator_vote(
    client, arena_challenge, admin_headers, user_headers, battle_worker, model_gateway
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    model_gateway.script(TRANSLATOR, fail="overloaded")

    battle_worker.drain()

    battle = read_battle(client, user_headers, battle_id)
    assert battle["status"] == "ready"
    assert battle["output_translation"] == "failed"
    assert battle["output_a_translated"] is None
    vote = client.post(f"/arena/battles/{battle_id}/vote", json={"result": "a"}, headers=user_headers)
    assert vote.status_code == 200, vote.text
    admin_view = read_battle(client, admin_headers, battle_id)
    assert "overloaded" in admin_view["output_translation_error"]


def test_untranslated_questions_wait_while_translated_ones_exist(
    client, arena_challenge, admin_headers, user_headers, battle_worker, model_gateway
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    model_gateway.script(TRANSLATOR, fail="overloaded")
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[1:2])

    for _ in range(3):
        battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
        assert read_battle(client, user_headers, battle_id)["source_text"] == QUESTIONS[0]
        client.post(f"/arena/battles/{battle_id}/skip", headers=user_headers)


def test_typed_text_is_given_as_typed_and_never_translated(
    client, arena_challenge, user_headers, battle_worker, model_gateway
):
    from test_battle_start import start_battle

    battle_id = start_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()

    battle = read_battle(client, user_headers, battle_id)
    assert battle["source_text"] is None
    assert battle["output_translation"] is None
    assert all(call.model_id != TRANSLATOR for call in model_gateway.calls)
