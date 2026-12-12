"""Arena Questions: an admin gives an Arena Challenge preset questions. From
then on users type nothing: each Battle there is given one of the questions
by the server, the one this user has had least, then the one battled least,
with the pair of Arena Models that has met least. A question a Battle used
cannot be deleted. Works together with Arena Evaluators.

OpenRouter is the in-memory ``model_gateway``.
"""

from test_arena_challenges import (  # noqa: F401  (arena_challenge, openrouter are fixtures)
    arena_challenge,
    listed,
    openrouter,
)
from test_arena_evaluators import add_evaluator, set_access
from test_battle_start import start_battle

QUESTIONS = ["སྟོང་པ་ཉིད་ཀྱི་དོན་ཅི།", "རྟེན་འབྱུང་གི་དོན་ཅི།", "བདེན་པ་གཉིས་ཀྱི་རྣམ་གཞག་བྲིས།"]


def questions_path(arena_challenge_id):
    return f"/arena/challenges/{arena_challenge_id}/questions"


def add_questions(client, headers, arena_challenge_id, texts):
    return client.post(questions_path(arena_challenge_id), json={"texts": texts}, headers=headers)


def questions_of(client, headers, arena_challenge_id):
    response = client.get(questions_path(arena_challenge_id), headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def start_preset_battle(client, headers, arena_challenge_id):
    return client.post("/arena/battles", json={"arena_challenge_id": arena_challenge_id}, headers=headers)


def vote(client, headers, battle_id):
    response = client.post(f"/arena/battles/{battle_id}/vote", json={"result": "a"}, headers=headers)
    assert response.status_code == 200, response.text


def test_an_admin_adds_questions_numbered_in_order(client, arena_challenge, admin_headers):
    response = add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS)

    assert response.status_code == 201, response.text
    listed_questions = questions_of(client, admin_headers, arena_challenge["id"])
    assert [(q["number"], q["text"]) for q in listed_questions] == list(enumerate(QUESTIONS, start=1))
    assert all(q["battles"] == 0 and q["votes"] == 0 for q in listed_questions)
    assert listed(client)[arena_challenge["id"]]["question_count"] == 3


def test_only_admins_add_questions(client, arena_challenge, user_headers):
    assert add_questions(client, user_headers, arena_challenge["id"], QUESTIONS).status_code == 403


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


def test_each_user_gets_every_question_before_any_repeats(
    client, arena_challenge, admin_headers, user_headers, battle_worker
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS)
    given = []
    for _ in QUESTIONS:
        battle_id = start_preset_battle(client, user_headers, arena_challenge["id"]).json()["id"]
        battle_worker.drain()
        given.append(client.get(f"/arena/battles/{battle_id}", headers=user_headers).json()["question_number"])
        vote(client, user_headers, battle_id)

    assert sorted(given) == [1, 2, 3]
    assert [q["votes"] for q in questions_of(client, admin_headers, arena_challenge["id"])] == [1, 1, 1]


def test_a_question_a_battle_used_cannot_be_deleted_but_an_unused_one_can(
    client, arena_challenge, admin_headers, user_headers
):
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[:1])
    start_preset_battle(client, user_headers, arena_challenge["id"])
    used = questions_of(client, admin_headers, arena_challenge["id"])[0]
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS[1:2])
    unused = questions_of(client, admin_headers, arena_challenge["id"])[1]

    assert client.delete(f"{questions_path(arena_challenge['id'])}/{used['id']}", headers=admin_headers).status_code == 409
    assert client.delete(f"{questions_path(arena_challenge['id'])}/{unused['id']}", headers=admin_headers).status_code == 204


def test_preset_questions_work_in_an_evaluators_only_arena_challenge(
    client, arena_challenge, admin_headers, make_user, headers_for
):
    evaluator, outsider = make_user(name="evaluator"), make_user(name="outsider")
    set_access(client, admin_headers, arena_challenge["id"], "evaluators")
    add_evaluator(client, admin_headers, arena_challenge["id"], "evaluator")
    add_questions(client, admin_headers, arena_challenge["id"], QUESTIONS)

    assert start_preset_battle(client, headers_for(outsider), arena_challenge["id"]).status_code == 403
    assert start_preset_battle(client, headers_for(evaluator), arena_challenge["id"]).status_code == 202
