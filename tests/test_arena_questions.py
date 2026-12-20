"""Arena Questions: an Arena Challenge with preset questions gives each Battle
one of them instead of typed text: the one this user has had least, then
the one battled least. Works together with Arena Evaluators.

OpenRouter is the in-memory ``model_gateway``.
"""

from test_battle_start import start_battle  # noqa: F401
from arena_setup import QUESTIONS, add_evaluator, add_questions, arena_challenge, listed, listed_for, openrouter, set_access, start_preset_battle  # noqa: F401


def vote(client, headers, battle_id):
    response = client.post(f"/arena/battles/{battle_id}/vote", json={"result": "a"}, headers=headers)
    assert response.status_code == 200, response.text


def test_empty_or_too_long_questions_are_refused(client, arena_challenge, admin_headers):
    assert add_questions(client, admin_headers, arena_challenge["id"], ["  "]).status_code == 400
    assert add_questions(client, admin_headers, arena_challenge["id"], ["x" * 2001]).status_code == 400
    assert add_questions(client, admin_headers, arena_challenge["id"], []).status_code in (400, 422)


def test_a_battle_is_given_a_preset_question_instead_of_typed_text(
    client, arena_challenge, admin_headers, user_headers
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])

    started = start_preset_battle(client, user_headers, arena_challenge["id"])
    battle = client.get(f"/arena/battles/{started.json()['id']}", headers=user_headers).json()

    assert started.status_code == 202, started.text
    # The models get the English version (test_translation.py has the rest).
    assert battle["source_text"] == QUESTIONS[0]
    assert battle["input_text"].endswith(QUESTIONS[0])
    assert battle["question_number"] == 1


def test_typed_text_is_refused_once_there_are_questions(client, arena_challenge, admin_headers, user_headers):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS)

    response = start_battle(client, user_headers, arena_challenge["id"], input_text="my own question")

    assert response.status_code == 400


def test_preset_questions_work_in_an_evaluators_only_arena_challenge(
    client, arena_challenge, admin_headers, make_user, headers_for
):
    evaluator, outsider = make_user(name="evaluator"), make_user(name="outsider")
    set_access(client, admin_headers, arena_challenge["id"], "evaluators")
    add_evaluator(client, admin_headers, arena_challenge["id"], "evaluator")
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS)

    assert start_preset_battle(client, headers_for(outsider), arena_challenge["id"]).status_code == 403
    assert start_preset_battle(client, headers_for(evaluator), arena_challenge["id"]).status_code == 202


def test_each_user_sees_how_many_questions_they_have_finished(
    client, arena_challenge, admin_headers, user_headers, battle_worker
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS)
    voted = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    battle_worker.drain()
    vote(client, user_headers, voted)
    skipped = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
    client.post(f"/arena/battles/{skipped}/skip", headers=user_headers)
    # Open, so not finished yet.
    start_preset_battle(client, user_headers, arena_challenge["id"])

    assert listed_for(client, user_headers)[arena_challenge["id"]]["questions_done"] == 2
    assert listed_for(client, admin_headers)[arena_challenge["id"]]["questions_done"] == 0
    assert listed(client)[arena_challenge["id"]]["questions_done"] == 0


def test_a_question_finished_twice_counts_once(
    client, arena_challenge, admin_headers, user_headers, battle_worker
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    for _ in range(2):
        battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
        battle_worker.drain()
        vote(client, user_headers, battle_id)

    assert listed_for(client, user_headers)[arena_challenge["id"]]["questions_done"] == 1
