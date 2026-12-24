"""Multiple choice from graded answers: wrong choices are real mistakes, people confirm, groups count as one."""
import datetime
import json
import threading
import uuid

import pytest

from models import Challenge
from models.platform import ChoiceQuestion, DatasetVersion, DraftRun, Paper, PaperTask
from service import choices, question_groups, scorer_catalogue
from test_answer_key import confirm as confirm_answer
from test_answer_key import entry, make, ungraded  # noqa: F401
from challenge_setup import category, jsonl  # noqa: F401
from test_grades import AIS, ais, call, expert, grade, invite, item, one, questions, worker  # noqa: F401
from test_papers import ROOT
from test_papers import start as start_test

FIXER = AIS[3]


def paths(client, headers, source, path="", expect=200, method="GET", **options):
    return call(client, headers, source, f"/choices{path}", expect, method, **options)


@pytest.fixture
def keyed(client, admin_headers, ungraded):  # noqa: F811
    """The first question has a confirmed answer and one wrong and one partly
    correct answer; every AI answered the second well."""
    first, second = [question["id"] for question in questions(client, admin_headers, ungraded)]
    answers = item(client, admin_headers, ungraded, first)["answers"]
    grade(client, admin_headers, ungraded, first, [one(answers[0], 95, "correct"), one(answers[1], 10, "wrong", note="Confuses the two."), one(answers[2], 50, "partly")])
    others = item(client, admin_headers, ungraded, second)["answers"]
    grade(client, admin_headers, ungraded, second, [one(answer, 90, "correct") for answer in others])
    make(client, admin_headers, ungraded)
    for question in (first, second):
        confirm_answer(client, admin_headers, ungraded, question, entry(client, admin_headers, ungraded, question)["answers"][0])
    return ungraded, first, answers


def proposal(wrong, partly, **changes):
    """What an AI returns: two real mistakes, one from a partly correct
    answer, one that no answer says, and one that repeats the correct choice."""
    words = wrong["text"]
    return {"point": "What they are", "question": "Which two?", "correct": "The right two", "wrong": [
        {"answer": wrong["label"], "said": words[:6], "choice": "The first mistake"},
        {"answer": wrong["label"], "said": words[-6:], "choice": "The second mistake"},
        {"answer": partly["label"], "said": partly["text"][:6], "choice": "Partly true"},
        {"answer": wrong["label"], "said": "never said this", "choice": "Invented"},
        {"answer": wrong["label"], "said": words[:6], "choice": "the right two."}], **changes}


def begin(client, headers, source, purpose="choices", expect=202, **changes):
    body = {"request_id": str(uuid.uuid4()), "purpose": purpose, "max_usd": 5, **({} if purpose == "giveaway" else {"model_id": FIXER}), **changes}
    return paths(client, headers, source, expect=expect, method="POST", json=body)


@pytest.fixture
def made(client, admin_headers, keyed, worker, ais):  # noqa: F811
    source, first, answers = keyed
    ais.script(FIXER, output=json.dumps({"questions": [proposal(answers[1], answers[2]), proposal(answers[1], answers[2], point="Another point", question="And which?")]}))
    begin(client, admin_headers, source)
    worker.drain()
    return source, first


def shown(client, headers, source, question, expect=200):
    return paths(client, headers, source, "/item", expect, params={"question": question})


def confirm(client, headers, source, question, expect=200, **changes):
    body = {"id": question["id"], "revision": question["revision"], "text": question["text"], "point": question["point"],
            "choices": [{"id": choice["id"], "text": choice["text"]} for choice in question["choices"]], **changes}
    return paths(client, headers, source, expect=expect, method="PUT", json=body)


def test_wrong_choices_are_words_of_answers_that_experts_called_wrong(client, admin_headers, made, ais, db):  # noqa: F811
    source, first = made
    state = paths(client, admin_headers, source)
    assert (state["total"], state["confirmed"], state["to_make"], state["stay_open"], state["to_check"]) == (2, 0, 0, 1, 2)
    question = shown(client, admin_headers, source, first)["questions"][0]
    assert {choice["text"] for choice in question["choices"]} == {"The right two", "The first mistake", "The second mistake"}
    assert all(choice["said"] and choice["answer"] == "B" for choice in question["choices"] if not choice["correct"])
    sent = db.query(PaperTask).one()
    assert not any(identifier in sent.system + sent.prompt for identifier in AIS) and len(json.loads(sent.prompt)["wrong_answers"]) == 1
    begin(client, admin_headers, source, expect=409)


@pytest.mark.parametrize("output", ['{"questions": []}', "No.", '{"questions": [{"point": "p", "question": "q", "correct": "c", "wrong": [{"answer": "B", "said": "x", "choice": "y"}]}]}'])
def test_without_two_real_mistakes_there_is_no_question(client, admin_headers, keyed, worker, ais, output):  # noqa: F811
    source, *_ = keyed
    ais.script(FIXER, output=output)
    begin(client, admin_headers, source)
    worker.drain()
    state = paths(client, admin_headers, source)
    assert (state["total"], state["to_make"], state["ready"]) == (0, 1, 0)
    paths(client, admin_headers, source, "/publish", 409, "POST")


def test_confirmed_questions_become_a_paper_of_their_own(client, admin_headers, made, db, category, storage):  # noqa: F811
    source, first = made
    paths(client, admin_headers, source, "/publish", 409, "POST")
    one_, two = shown(client, admin_headers, source, first)["questions"]
    confirm(client, admin_headers, source, one_, text="Which two truths?")
    paper = paths(client, admin_headers, source, "/publish", method="POST")
    assert (paper["kind"], paper["question_count"], paper["has_key"], paper["version"]) == ("letters", 1, True, 1)
    paths(client, admin_headers, source, "/publish", 409, "POST")
    confirm(client, admin_headers, source, two)
    again = paths(client, admin_headers, source, "/publish", method="POST")
    assert (again["id"], again["version"], again["question_count"]) == (paper["id"], 2, 2)
    db.expire_all()
    case = db.get(Paper, uuid.UUID(paper["id"])).cases[0]
    lines = case["input"].split("\n")
    assert lines[0] == "Which two truths?" and lines[1 + "ABC".index(case["reference"])] == f"{case['reference']}. The right two"
    assert case["group"] == first and [choice["ai"] for choice in case["made_from"]["choices"]].count(AIS[1]) + [choice["ai"] for choice in case["made_from"]["choices"]].count(None) >= 1
    assert "every AI answered them well" in client.get(f"{ROOT}/{paper['id']}", headers=admin_headers).json()["versions"][0]["note"]
    # The open questions are still their own paper.
    assert call(client, admin_headers, source)["kind"] == "written"

    test = start_test(client, admin_headers, again, methods=["script"], model_ids=[], judge_model_ids=[], prompt=None, rubric=None)
    cases = db.query(DatasetVersion).filter_by(evaluation_id=uuid.UUID(test["id"])).one().cases
    assert all("made_from" not in case and case["group"] == first for case in cases)
    benchmark = db.get(Challenge, uuid.UUID(test["benchmark_id"]))
    assert b"group" not in storage.get(benchmark.inputs_key)
    result = scorer_catalogue.score("mcq_accuracy", {}, {case["id"]: case["reference"] for case in cases}, {cases[0]["id"]: cases[0]["reference"]}, {})
    assert question_groups.apply(db, benchmark, result).details["groups"] == 1


def test_a_group_counts_as_one_question(monkeypatch):
    class Known:
        def __getattr__(self, name):
            return lambda *args, **kwargs: self

        def scalar(self):
            return [{"id": "1", "group": "x"}, {"id": "2", "group": "x"}, {"id": "3", "group": "x"}, {"id": "4"}]

    key = {str(number): "A" for number in range(1, 5)}
    result = scorer_catalogue.score("mcq_accuracy", key, key, {**key, "4": "B"}, {})
    assert result.headline_metric == 0.75
    changed = question_groups.apply(Known(), Challenge(scorer_name="mcq_accuracy"), result)
    assert (changed.headline_metric, changed.details["groups"], changed.details["n_correct"]) == (0.5, 2, 3)
    assert question_groups.apply(Known(), Challenge(scorer_name="cer"), result) is result


def test_choices_that_give_the_answer_away_are_written_again(client, admin_headers, made, worker, ais, clock):  # noqa: F811
    source, first = made
    for question in shown(client, admin_headers, source, first)["questions"]:
        confirm(client, admin_headers, source, question)
    listed, list_models = [], ais.list_models
    ais.list_models = lambda: (listed.append(1), list_models())[1]
    options = paths(client, admin_headers, source, "/options", params={"purpose": "giveaway"})
    assert len(listed) <= 2  # the list is long, so it is not read again for each AI
    ais.list_models = list_models
    assert options["count"] == 2 and len(options["models"]) == 1

    # Every AI finds the right one, wherever it stands.
    def finds(prompt):
        return next(line[0] for line in prompt.split("\n") if line.endswith("The right two"))
    seen = []
    real = ais.complete
    lock = threading.Lock()

    def complete(model, system, user, settings):
        with lock:
            assert settings.max_tokens == 1000
            seen.append(user)
            ais.script(model, output=finds(user))
            return real(model, system, user, settings)

    ais.complete = complete
    clock.advance(datetime.timedelta(minutes=1))
    begin(client, admin_headers, source, "giveaway")
    worker.drain()
    ais.complete = real
    assert seen and not any("Which" in prompt for prompt in seen) and len(set(map(finds, seen))) > 1
    state = paths(client, admin_headers, source)
    assert (state["run"]["purpose"], state["run"]["failed"], state["given_away"], state["ready"], state["to_check"]) == ("giveaway", 0, 2, 0, 0)
    paths(client, admin_headers, source, "/publish", 409, "POST")

    ais.script(FIXER, output=json.dumps({"choices": [{"number": number, "text": f"Alike {number}"} for number in (1, 2, 3)]}))
    clock.advance(datetime.timedelta(minutes=1))
    begin(client, admin_headers, source, "rewrite")
    worker.drain()
    question = shown(client, admin_headers, source, first)["questions"][0]
    assert (question["status"], question["giveaway"]) == ("proposed", None)
    assert next(choice["text"] for choice in question["choices"] if choice["correct"]) == "Alike 1"
    assert paths(client, admin_headers, source)["to_check"] == 2


def test_luck_is_not_a_giveaway():
    row = ChoiceQuestion(choices=[{}] * 4, giveaway={"asked": 12, "right": 5})
    assert not choices.gives_away(row)
    row.giveaway = {"asked": 12, "right": 7}
    assert choices.gives_away(row)


def test_a_person_can_only_correct_or_remove_choices(client, admin_headers, made, expert, db):  # noqa: F811
    source, first = made
    person, headers = expert
    question = shown(client, admin_headers, source, first)["questions"][0]
    wrong = [choice for choice in question["choices"] if not choice["correct"]]
    texts = [{"id": choice["id"], "text": choice["text"]} for choice in question["choices"]]
    confirm(client, admin_headers, source, question, choices=[*texts, {"id": "mine", "text": "Invented"}], expect=422)
    confirm(client, admin_headers, source, question, choices=[text for text in texts if text["id"] != wrong[0]["id"]], expect=422)
    confirm(client, admin_headers, source, question, choices=[{**text, "text": "Same"} for text in texts], expect=422)
    confirm(client, admin_headers, source, question, revision=9, expect=409)

    invite(client, admin_headers, source, person)
    shown(client, headers, source, first, 403)
    confirm(client, headers, source, question, expect=403)
    answers = item(client, headers, source, first)["answers"]
    grade(client, headers, source, first, [one(answer, 10, "wrong") for answer in answers])
    assert confirm(client, headers, source, question)["questions"][0]["confirmed_by"] == person.username
    paths(client, headers, source, "/publish", 403, "POST")
    # An expert changes their mind: the answer is not wrong any more.
    answers = item(client, headers, source, first)["answers"]
    grade(client, headers, source, first, [one(answers[1], 50, "partly", revision=answers[1]["grade"]["revision"])])
    assert "no longer graded as wrong" in paths(client, admin_headers, source, "/publish", 422, "POST")["detail"]


def test_other_people_never_see_the_choices(client, admin_headers, user_headers, made, db):
    source, first = made
    paths(client, user_headers, source, expect=404)
    shown(client, user_headers, source, first, 404)
    assert db.query(DraftRun).filter_by(purpose="choices").count() == 1
    question = shown(client, admin_headers, source, first)["questions"][0]
    assert client.delete(f"{ROOT}/{source['id']}/choices/{question['id']}", headers=admin_headers).status_code == 204
    assert client.delete(f"{ROOT}/{source['id']}", headers=admin_headers).status_code == 204
    assert db.query(ChoiceQuestion).count() == 0
