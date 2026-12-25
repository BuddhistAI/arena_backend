"""An AI judge: tried on what people graded, used only after its owner saw the agreement."""
import datetime
import json
import uuid

import pytest

from models.platform import AiJudge, AnswerGrade, DraftRun, JudgeGrade, PaperTask
from service import answer_judge
from test_drafts import start, usage
from test_grades import AIS, ais, call, expert, grade, invite, item, one, questions, worker  # noqa: F401
from test_papers import ROOT, jsonl, paper

JUDGE = AIS[3]


def judge(client, headers, source, path="", expect=200, method="GET", **options):
    return call(client, headers, source, f"/judge{path}", expect, method, **options)


def begin(client, headers, source, purpose="trial", expect=202, **changes):
    body = {"request_id": str(uuid.uuid4()), "purpose": purpose, "max_usd": 50, **({"model_id": JUDGE} if purpose == "trial" else {}), **changes}
    return judge(client, headers, source, expect=expect, method="POST", json=body)


def says(ais, verdict="correct", score=90, **changes):  # noqa: F811
    ais.script(JUDGE, output=json.dumps({"reason": "It names the point.", "verdict": verdict, "score": score, **changes}), usage=usage("0.001"))


@pytest.fixture
def graded(client, admin_headers, worker):  # noqa: F811
    """Eleven questions, two AIs: ten questions graded, the first answer correct, the second wrong."""
    source = paper(client, admin_headers, jsonl(*({"question": f"Question {n}?", "answer": f"SECRET {n}"} for n in range(11))))
    start(client, admin_headers, source, model_ids=AIS[:2])
    worker.drain()
    for question in questions(client, admin_headers, source)[:10]:
        answers = item(client, admin_headers, source, question["id"])["answers"]
        grade(client, admin_headers, source, question["id"], [one(answers[0], 90, "correct"), one(answers[1], 10, "wrong", note="PEOPLE SAY")])
    return source


@pytest.fixture
def tried(client, admin_headers, graded, worker, ais):  # noqa: F811
    says(ais)
    begin(client, admin_headers, graded)
    worker.drain()
    return graded


def test_the_owner_sees_the_agreement_before_the_judge_can_be_used(client, admin_headers, graded, worker, ais, db, clock):  # noqa: F811
    begin(client, admin_headers, graded, "judge", 409)
    judge(client, admin_headers, graded, "/options", 409, params={"purpose": "judge"})
    options = judge(client, admin_headers, graded, "/options")
    assert options["count"] == 20
    says(ais)
    before = len(ais.calls)
    begin(client, admin_headers, graded)
    worker.drain()
    sent = [entry.user + entry.system for entry in ais.calls[before:]]
    assert len(sent) == 20 and not any(word in text for text in sent for word in ("SECRET", "PEOPLE SAY", *AIS))

    state = judge(client, admin_headers, graded)["judge"]
    agreement = state["agreement"]
    assert (agreement["answers"], agreement["same"], agreement["milder"], agreement["stricter"], agreement["false_correct"]) == (20, 10, 10, 0, 10)
    assert agreement["score_difference"] == 40 and agreement["differences"][0]["reason"] == "It names the point."
    assert (state["can_use"], state["used"], state["results"], state["left"]) == (True, False, None, 2)
    begin(client, admin_headers, graded, "judge", 409)

    judge(client, admin_headers, graded, "/use", 409, "POST", json={"same": 20, "answers": 20})
    used = judge(client, admin_headers, graded, "/use", method="POST", json={"same": 10, "answers": 20})["judge"]
    assert used["used"] and used["results"]["graded_by"] == "ai"
    assert db.query(AiJudge).one().agreement["same"] == 10

    assert judge(client, admin_headers, graded, "/options", params={"purpose": "judge"})["count"] == 2
    clock.advance(datetime.timedelta(minutes=1))
    begin(client, admin_headers, graded, "judge")
    worker.drain()
    state = judge(client, admin_headers, graded)
    assert (state["judge"]["left"], state["judge"]["results"]["questions"], state["run"]["purpose"]) == (0, 11, "judge")
    begin(client, admin_headers, graded, "judge", 409)
    # The scores of people stay their own.
    people = call(client, admin_headers, graded, "/grades/results")
    assert (people["graded_by"], people["questions"]) == ("people", 10) and db.query(AnswerGrade).count() == 20


def test_the_correct_answers_go_to_the_judge_only_when_the_owner_says_so(client, admin_headers, graded, worker, ais, db):  # noqa: F811
    says(ais)
    begin(client, admin_headers, graded, with_key=True)
    worker.drain()
    assert all("SECRET" in task.prompt for task in db.query(PaperTask))
    assert judge(client, admin_headers, graded)["judge"]["with_key"]


def test_a_judge_needs_enough_answers_that_people_graded(client, admin_headers, worker, ais):  # noqa: F811
    source = paper(client, admin_headers)
    start(client, admin_headers, source, model_ids=AIS[:2])
    worker.drain()
    assert judge(client, admin_headers, source)["to_grade_first"] == answer_judge.FEWEST
    begin(client, admin_headers, source, expect=409)


def test_a_new_version_needs_a_new_trial(client, admin_headers, tried, worker, ais, db):  # noqa: F811
    judge(client, admin_headers, tried, "/use", method="POST", json={"same": 10, "answers": 20})
    question = questions(client, admin_headers, tried)[0]["id"]
    call(client, admin_headers, tried, "/key", method="PUT", json={"question": question, "text": "New", "guide": {"must": ["The point"], "wrong": [], "sources": []}})
    call(client, admin_headers, tried, "/key/publish", method="POST")
    state = judge(client, admin_headers, tried)["judge"]
    assert (state["stale"], state["used"], state["can_use"], state["results"]) == (True, False, False, None)
    begin(client, admin_headers, tried, "judge", 409)
    judge(client, admin_headers, tried, "/use", 409, "POST", json={"same": 10, "answers": 20})
    begin(client, admin_headers, tried)
    worker.drain()
    assert any("The point" in task.prompt for task in db.query(PaperTask)) and db.query(AiJudge).count() == 2


@pytest.mark.parametrize("output", ["Good!", '{"verdict": "great", "score": 5}', '{"verdict": "correct", "score": 101}', '{"verdict": "correct", "score": true}'])
def test_an_unusable_grade_counts_for_nothing_and_can_be_tried_again(client, admin_headers, graded, worker, ais, db, output):  # noqa: F811
    ais.script(JUDGE, output=output)
    begin(client, admin_headers, graded)
    worker.drain()
    state = judge(client, admin_headers, graded)
    assert (state["run"]["failed"], state["judge"]["trial_left"], state["judge"]["can_use"]) == (20, 20, False)
    judge(client, admin_headers, graded, "/use", 409, "POST", json={"same": 0, "answers": 0})
    says(ais)
    begin(client, admin_headers, graded)
    worker.drain()
    assert db.query(AiJudge).count() == 1 and db.query(JudgeGrade).count() == 20


def test_people_who_differ_are_no_measure(client, admin_headers, tried, expert):  # noqa: F811
    person, headers = expert
    invite(client, admin_headers, tried, person)
    question = questions(client, headers, tried)[0]["id"]
    answers = item(client, headers, tried, question)["answers"]
    grade(client, headers, tried, question, [one(answers[0], 90, "correct"), one(answers[1], 50, "partly")])
    state = judge(client, admin_headers, tried)["judge"]
    assert (state["agreement"]["answers"], state["agreement"]["people_differ"], state["between_people"]) == (19, 1, {"pairs": 2, "same": 1})
    # The judge is the owner's business.
    judge(client, headers, tried, expect=403)
    begin(client, headers, tried, expect=403)


def test_a_judge_is_not_turned_on_while_it_works(client, admin_headers, tried, db):
    run = db.query(DraftRun).filter_by(purpose="trial").one()
    run.status = "running"
    db.commit()
    judge(client, admin_headers, tried, "/use", 409, "POST", json={"same": 10, "answers": 20})
    db.query(PaperTask).delete()
    db.delete(run)
    db.commit()
    assert judge(client, admin_headers, tried, "/use", method="POST", json={"same": 10, "answers": 20})["judge"]["used"]


def test_the_grades_of_a_judge_go_with_the_answers(client, admin_headers, tried, db):
    assert client.delete(f"{ROOT}/{tried['id']}", headers=admin_headers).status_code == 204
    assert db.query(JudgeGrade).count() == db.query(AiJudge).count() == 0
