"""Graded answers become an answer key, and only a person confirms."""
import json
import uuid

import pytest

from models.platform import DatasetVersion, DraftRun, KeyAnswer, Paper, PaperTask
from test_drafts import usage
from test_grades import AIS, ais, answered, call, expert, grade, invite, item, one, questions, worker  # noqa: F401
from test_papers import SHARE, ROOT, jsonl, paper
from test_papers import start as start_test

FIXER = AIS[3]


@pytest.fixture
def ungraded(client, admin_headers, worker):  # noqa: F811
    """Two questions without correct answers, answered by three AIs."""
    from test_drafts import start
    source = paper(client, admin_headers, jsonl({"question": "What are the two truths?"}, {"question": "Who wrote it?"}))
    start(client, admin_headers, source, model_ids=AIS[:3])
    worker.drain()
    return source


@pytest.fixture
def graded(client, admin_headers, ungraded):  # noqa: F811
    """The first question has a correct answer, the second only a partly correct one."""
    first, second = [entry["id"] for entry in questions(client, admin_headers, ungraded)]
    answers = item(client, admin_headers, ungraded, first)["answers"]
    grade(client, admin_headers, ungraded, first, [one(answers[0], 95, "correct"), one(answers[1], 10, "wrong", note="Confuses the two."), one(answers[2], 50, "partly")])
    answers = item(client, admin_headers, ungraded, second)["answers"]
    text = answers[1]["text"]
    grade(client, admin_headers, ungraded, second, [
        one(answers[0], 5, "wrong"), one(answers[2], 5, "wrong"),
        one(answers[1], 70, "partly", marks=[{"start": 0, "end": len("Answer 0"), "note": "Say who."}, {"start": text.index("emptiness"), "end": len(text), "note": "Name the view."}])])
    return ungraded, first, second


def key(client, headers, source, path="", expect=200, method="GET", **options):
    return call(client, headers, source, f"/key{path}", expect, method, **options)


def make(client, headers, source, expect=202, **changes):
    return key(client, headers, source, expect=expect, method="POST", json={"request_id": str(uuid.uuid4()), **changes})


def entry(client, headers, source, question, expect=200):
    return key(client, headers, source, "/item", expect, params={"question": question})


def confirm(client, headers, source, question, answer=None, expect=200, **changes):
    known = {name: answer[name] for name in ("id", "revision", "tradition", "text", "guide")} if answer else {}
    return key(client, headers, source, expect=expect, method="PUT", json={"question": question, **known, **changes})


def fixed(model_gateway, **changes):
    value = {"changes": [{"before": "emptiness", "after": "the emptiness of self", "note": 2}, {"before": "not there", "after": "x", "note": 1}],
             "must": ["Names the view"], "wrong": ["Leaves out who says it"], "sources": [], **changes}
    model_gateway.script(FIXER, output=f"```json\n{json.dumps(value)}\n```", usage=usage("0.002"))


def test_a_paper_of_only_questions_becomes_a_benchmark_through_people(client, admin_headers, graded, worker, ais, db):  # noqa: F811
    source, first, second = graded
    options = key(client, admin_headers, source, "/options")
    price = next(model["most_usd"] for model in options["models"] if model["id"] == FIXER)
    assert options["count"] == 2 and price > 0
    fixed(ais)
    begun = make(client, admin_headers, source, model_id=FIXER, max_usd=price)
    assert (begun["run"]["status"], begun["run"]["total"], begun["run"]["budget_usd"]) == ("queued", 2, pytest.approx(price))
    worker.drain()

    state = key(client, admin_headers, source)
    assert [entry["status"] for entry in state["questions"]] == ["proposed", "proposed"]
    assert (state["run"]["done"], state["run"]["spent_usd"], state["to_make"], state["to_publish"]) == (2, pytest.approx(0.004), 0, 0)

    # A wholly correct answer stays word for word, whatever the AI says.
    correct = entry(client, admin_headers, source, first)["answers"][0]
    assert correct["text"] == correct["began_with"] and correct["changes"] == []
    # The other changes only as listed, each change with its note.
    repaired = entry(client, admin_headers, source, second)["answers"][0]
    assert repaired["text"] == repaired["began_with"].replace("emptiness", "the emptiness of self")
    assert repaired["changes"] == [{"before": "emptiness", "after": "the emptiness of self", "note": "Name the view."}]
    assert repaired["guide"] == {"must": ["Names the view"], "wrong": ["Leaves out who says it"], "sources": []}

    # Nothing is in the paper before a person confirms and publishes.
    key(client, admin_headers, source, "/publish", 409, "POST")
    assert call(client, admin_headers, source)["answered_count"] == 0
    confirm(client, admin_headers, source, first, correct)
    seen = key(client, admin_headers, source, "/publish", method="POST")
    assert (seen["version"], seen["answered_count"], seen["has_key"]) == (2, 1, False)
    done = confirm(client, admin_headers, source, second, repaired, text="Śāntideva wrote it.")["answers"][0]
    assert (done["status"], done["changes"], done["revision"]) == ("confirmed", [], 2) and done["confirmed_by"] and done["confirmed_at"]
    seen = key(client, admin_headers, source, "/publish", method="POST")
    assert (seen["version"], seen["has_key"]) == (3, True)
    assert [question["answer"] for question in seen["questions"]] == [correct["text"], "Śāntideva wrote it."]
    key(client, admin_headers, source, "/publish", 409, "POST")


def test_without_an_ai_the_best_answer_and_the_notes_are_proposed(client, admin_headers, graded, db):
    source, first, second = graded
    state = make(client, admin_headers, source)
    assert state["run"] is None and [entry["status"] for entry in state["questions"]] == ["proposed", "proposed"]
    found = entry(client, admin_headers, source, second)
    assert found["answers"][0]["guide"]["wrong"][0] == "Answer 0: Say who." or "Say who." in found["answers"][0]["guide"]["wrong"][0]
    assert {note["note"] for note in found["notes"]} == {"Say who.", "Name the view."}
    make(client, admin_headers, source, expect=409)
    assert db.query(DraftRun).filter_by(purpose="key").count() == 0


@pytest.mark.parametrize("output", ["I cannot do this.", "[]", '{"changes": 3, "must": '])
def test_an_unusable_text_of_the_ai_makes_no_proposal_and_can_be_tried_again(client, admin_headers, graded, worker, ais, db, output):  # noqa: F811
    source, first, _ = graded
    ais.script(FIXER, output=output)
    make(client, admin_headers, source, model_id=FIXER, max_usd=5)
    worker.drain()
    state = key(client, admin_headers, source)
    assert (state["run"]["status"], state["run"]["failed"], state["to_make"]) == ("completed", 2, 2)
    assert {row.problem for row in db.query(PaperTask)} == {"unusable"}
    fixed(ais)
    make(client, admin_headers, source, model_id=FIXER, max_usd=5)
    worker.drain()
    assert key(client, admin_headers, source)["to_make"] == 0


def test_the_ai_gets_no_names_and_the_cost_has_a_limit(client, admin_headers, graded, worker, ais, user_headers):  # noqa: F811
    source, *_ = graded
    make(client, admin_headers, source, model_id=FIXER, max_usd=0, expect=409)
    make(client, admin_headers, source, model_id="not/there", max_usd=5, expect=422)
    fixed(ais)
    before, request = len(ais.calls), str(uuid.uuid4())
    for _ in range(2):  # the same request twice pays once
        make(client, admin_headers, source, model_id=FIXER, max_usd=5, request_id=request)
    worker.drain()
    sent = ais.calls[before:]
    assert len(sent) == 2 and not any(identifier in call.system + call.user for call in sent for identifier in AIS)
    key(client, user_headers, source, expect=404)


def test_each_tradition_can_have_its_own_answer(client, admin_headers, graded, db):
    source, first, second = graded
    make(client, admin_headers, source)
    proposed = entry(client, admin_headers, source, first)["answers"][0]
    confirm(client, admin_headers, source, first, proposed, tradition="Gelug", guide={"must": ["Both truths"], "wrong": [], "sources": []})
    confirm(client, admin_headers, source, first, text="Another view.", tradition="gelug", expect=409)
    answers = confirm(client, admin_headers, source, first, text="Another view.", tradition="Jonang")["answers"]
    assert [answer["tradition"] for answer in answers] == ["Gelug", "Jonang"]
    # A proposal that nobody confirmed is not published with the others.
    key(client, admin_headers, source, "/publish", method="POST")
    db.expire_all()
    cases = db.get(Paper, uuid.UUID(source["id"])).cases
    assert [answer["tradition"] for answer in cases[0]["accepted"]] == ["Gelug", "Jonang"] and "reference" not in cases[1]

    confirm(client, admin_headers, source, second, entry(client, admin_headers, source, second)["answers"][0])
    key(client, admin_headers, source, "/publish", method="POST")
    test = start_test(client, admin_headers, source, reference_mode="reference")
    given = db.query(DatasetVersion).filter_by(evaluation_id=uuid.UUID(test["id"])).one().cases
    assert "Correct answer (Jonang): Another view." in given[0]["reference"] and "- Both truths" in given[0]["reference"]
    assert not {"accepted", "guide"} & given[0].keys()


def test_others_get_neither_the_answers_nor_the_guide(client, admin_headers, user_headers, graded, db):
    source, first, second = graded
    make(client, admin_headers, source)
    for question in (first, second):
        confirm(client, admin_headers, source, question, entry(client, admin_headers, source, question)["answers"][0], guide={"must": ["SECRET"], "wrong": [], "sources": []})
    key(client, admin_headers, source, "/publish", method="POST")
    assert client.patch(f"{ROOT}/{source['id']}", headers=admin_headers, json=SHARE).status_code == 200
    seen = client.get(f"{ROOT}/{source['id']}", headers=user_headers)
    assert "SECRET" not in seen.text and "answer" not in seen.json()["questions"][0]
    test = start_test(client, user_headers, source)
    given = db.query(DatasetVersion).filter_by(evaluation_id=uuid.UUID(test["id"])).one().cases
    assert "SECRET" not in str(given) and "reference" not in given[0]


def test_an_expert_confirms_only_what_they_have_graded(client, admin_headers, graded, expert):  # noqa: F811
    source, first, second = graded
    person, headers = expert
    invite(client, admin_headers, source, person)
    make(client, admin_headers, source)
    assert key(client, headers, source)["questions"] == []
    entry(client, headers, source, first, 403)
    answers = item(client, headers, source, first)["answers"]
    grade(client, headers, source, first, [one(answer) for answer in answers])
    state = key(client, headers, source)
    assert [question["id"] for question in state["questions"]] == [first] and "to_publish" not in state
    done = confirm(client, headers, source, first, entry(client, headers, source, first)["answers"][0])
    assert done["answers"][0]["confirmed_by"] == person.username
    confirm(client, headers, source, second, text="x", expect=403)
    key(client, headers, source, "/publish", 403, "POST")


def test_an_older_page_changes_nothing_and_the_last_answer_stays(client, admin_headers, graded, db):
    source, first, _ = graded
    make(client, admin_headers, source)
    old = entry(client, admin_headers, source, first)["answers"][0]
    new = confirm(client, admin_headers, source, first, old)["answers"][0]
    confirm(client, admin_headers, source, first, old, text="Older page", expect=409)
    key(client, admin_headers, source, "/publish", method="POST")
    path = f"{ROOT}/{source['id']}/key/{new['id']}"
    assert client.delete(path, headers=admin_headers).status_code == 409
    other = confirm(client, admin_headers, source, first, text="Second", tradition="Nyingma")["answers"][1]
    assert client.delete(f"{ROOT}/{source['id']}/key/{other['id']}", headers=admin_headers).status_code == 204
    call(client, admin_headers, source, "/questions", method="POST", files={"questions_file": ("q.jsonl", jsonl({"question": "New?"}))})
    assert db.query(KeyAnswer).count() == 0
