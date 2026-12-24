"""AIs answer the questions of a paper, and experts grade every answer."""
import uuid
from decimal import Decimal

import pytest

from arena_setup import openrouter_lists
from models.platform import AnswerGrade, Draft
from service import drafts
from test_drafts import look, start, table, usage
from test_papers import ROOT, jsonl, paper

AIS = ["openai/one", "anthropic/two", "google/three", "qwen/four"]


@pytest.fixture
def ais(model_gateway):
    openrouter_lists(model_gateway, {identifier: identifier for identifier in AIS})
    for number, identifier in enumerate(AIS):
        model_gateway.script(identifier, output=f"Answer {number}: བཀྲ་ཤིས and emptiness.", usage=usage("0.001"))
    return model_gateway


@pytest.fixture
def worker(app, ais, storage, clock):
    import database

    return drafts.DraftWorker(database.SessionLocal, lambda: ais, lambda: storage, clock)


@pytest.fixture
def expert(make_user, headers_for):
    person = make_user()
    return person, headers_for(person)


@pytest.fixture
def answered(client, admin_headers, worker):
    source = paper(client, admin_headers)
    start(client, admin_headers, source, model_ids=AIS)
    worker.drain()
    return source


def call(client, headers, source, path="", expect=200, method="GET", **options):
    response = client.request(method, f"{ROOT}/{source['id']}{path}", headers=headers, **options)
    assert response.status_code == expect, response.text
    return response.json()


def questions(client, headers, source):
    return call(client, headers, source, "/grades")["questions"]


def item(client, headers, source, question, expect=200):
    return call(client, headers, source, "/grades/item", expect, params={"question": question})


def grade(client, headers, source, question, changes, expect=200):
    return call(client, headers, source, "/grades", expect, "PUT", json={"question": question, "grades": changes})


def one(answer, score=80, verdict="correct", revision=0, **changes):
    return {"answer": answer["id"], "score": score, "verdict": verdict, "revision": revision, **changes}


def invite(client, headers, source, person, expect=200):
    return call(client, headers, source, "/graders", expect, "POST", json={"user_id": person.id})


def test_every_ai_answers_every_question_once_within_the_cost_shown_before(client, admin_headers, worker, ais):
    source = paper(client, admin_headers)
    options = call(client, admin_headers, source, "/drafts/options")
    assert {model["id"] for model in options["models"]} == set(AIS) and options["files"] == {"practice": 0, "all": 2}
    most = sum(model["most_usd"]["all"] for model in options["models"])
    begun = start(client, admin_headers, source, model_ids=AIS, max_usd=most)
    assert (begun["total"], begun["run"]["budget_usd"]) == (8, pytest.approx(most))
    worker.drain()

    seen = look(client, admin_headers, source)
    assert (seen["run"]["status"], seen["ready"]) == ("completed", 8)
    assert seen["files"][0]["question"] == "What are the two truths?"
    assert not any(identifier in str(seen) for identifier in AIS)
    assert len(ais.calls) == 8 and {sent.user for sent in ais.calls} == {"What are the two truths?", "Who wrote the Bodhicaryāvatāra?"}
    # The correct answer never goes to the AIs, and the price cannot rise after the start.
    assert all("Conventional" not in sent.system + sent.user and sent.settings.max_prompt_price > 0 for sent in ais.calls)
    start(client, admin_headers, source, model_ids=AIS, expect=409)


def test_translations_are_asked_for_in_the_right_languages(client, admin_headers, worker, ais):
    source = paper(client, admin_headers, jsonl({"question": "བཀྲ་ཤིས།"}), kind="translations", input_language="bo")
    start(client, admin_headers, source, model_ids=AIS[:1])
    worker.drain()
    assert "from Tibetan into English" in ais.calls[0].system


def test_kinds_that_a_program_grades_get_no_answers_here(client, admin_headers, ais):
    letters = paper(client, admin_headers, jsonl({"question": "A or B?", "answer": "A"}), kind="letters")
    call(client, admin_headers, letters, "/drafts/options", 422)
    call(client, admin_headers, letters, "/grades", 404)


def test_an_expert_grades_four_answers_and_the_owner_reads_every_note(client, admin_headers, answered, expert):
    person, headers = expert
    call(client, headers, answered, "/grades", 404)
    assert [entry["username"] for entry in invite(client, admin_headers, answered, person)["experts"]] == [person.username]

    seen = call(client, headers, answered, "/grades")
    assert seen["role"] == "expert" and "experts" not in seen
    first = seen["questions"][0]
    assert (first["answers"], first["status"]) == (4, "open") and "differ" not in first
    shown = item(client, headers, answered, first["id"])
    assert [answer["label"] for answer in shown["answers"]] == ["A", "B", "C", "D"]
    # Neither the names of the AIs nor the correct answer.
    assert not any(secret in str((seen, shown)) for secret in [*AIS, "Conventional"])

    text = shown["answers"][0]["text"]
    begin = text.index("emptiness")
    changes = [one(answer, score=100 - 10 * place) for place, answer in enumerate(shown["answers"])]
    changes[0].update(verdict="partly", note="Good otherwise.", marks=[{"start": begin, "end": begin + 9, "note": " Say whose view this is. "}])
    kept = grade(client, headers, answered, first["id"], changes)["answers"][0]["grade"]
    assert kept["marks"] == [{"start": begin, "end": begin + 9, "quote": "emptiness", "note": "Say whose view this is."}] and kept["revision"] == 1
    assert questions(client, headers, answered)[0]["status"] == "done"

    notes = call(client, admin_headers, answered, "/grades/notes")["items"]
    assert len(notes) == 4 and notes[0]["person"] == person.username
    assert (notes[0]["score"], notes[0]["verdict"], notes[0]["marks"][0]["quote"]) == (100, "partly", "emptiness")
    call(client, headers, answered, "/grades/notes", 403)
    call(client, headers, answered, "/grades/results", 403)
    call(client, headers, answered, "/graders", 403, "POST", json={"user_id": person.id})
    call(client, headers, answered, "/drafts", 404)
    call(client, admin_headers, answered, f"/graders/{person.id}", method="DELETE")
    call(client, headers, answered, "/grades", 404)


def test_people_grade_without_seeing_each_other_and_the_owner_sees_where_they_differ(client, admin_headers, answered, expert):
    person, headers = expert
    invite(client, admin_headers, answered, person)
    question = questions(client, headers, answered)[0]["id"]
    answers = item(client, headers, answered, question)["answers"]
    grade(client, headers, answered, question, [one(answer) for answer in answers])
    assert all(answer["grade"] is None for answer in item(client, admin_headers, answered, question)["answers"])
    grade(client, admin_headers, answered, question, [one(answers[0], 0, "wrong")])
    state = questions(client, admin_headers, answered)[0]
    assert (state["status"], state["graded_by"], state["differ"]) == ("started", 1, True)


def test_unfinished_work_is_kept_but_counts_only_with_score_and_verdict(client, admin_headers, answered):
    question = questions(client, admin_headers, answered)[0]["id"]
    answer = item(client, admin_headers, answered, question)["answers"][0]
    grade(client, admin_headers, answered, question, [one(answer, score=0, verdict=None, note="Later")])
    assert questions(client, admin_headers, answered)[0]["status"] == "open"
    assert call(client, admin_headers, answered, "/grades/notes")["items"] == []
    grade(client, admin_headers, answered, question, [one(answer, score=0, verdict="wrong", revision=1)])
    assert questions(client, admin_headers, answered)[0]["status"] == "started"


def test_an_older_page_or_wrong_words_change_nothing(client, admin_headers, answered, db):
    question = questions(client, admin_headers, answered)[0]["id"]
    first, second, *_ = item(client, admin_headers, answered, question)["answers"]
    grade(client, admin_headers, answered, question, [one(first)])
    # All or none: the second answer is not kept either.
    grade(client, admin_headers, answered, question, [one(second), one(first, 10)], expect=409)
    assert db.query(AnswerGrade).count() == 1
    # The same grade once more is no change.
    assert grade(client, admin_headers, answered, question, [one(first, revision=1)])["answers"][0]["grade"]["revision"] == 1
    for marks in ([{"start": 0, "end": 9999, "note": "x"}], [{"start": 5, "end": 5, "note": "x"}], [{"start": 0, "end": 3, "note": "  "}]):
        grade(client, admin_headers, answered, question, [one(second, marks=marks)], expect=422)
    grade(client, admin_headers, answered, question, [one(second, 101)], expect=422)
    grade(client, admin_headers, answered, question, [one(second), one(second)], expect=422)
    grade(client, admin_headers, answered, question, [one({"id": str(uuid.uuid4())})], expect=409)
    grade(client, admin_headers, answered, "nothing", [one(first)], expect=404)


def test_the_names_appear_once_enough_is_graded(client, admin_headers, answered, db):
    writers = {str(row.id): row.writer for row in db.query(Draft)}
    both = [entry["id"] for entry in questions(client, admin_headers, answered)]
    for place, question in enumerate(both):
        before = call(client, admin_headers, answered, "/grades/results")
        assert (before["left"], before["ais"]) == (2 - place, [])
        answers = item(client, admin_headers, answered, question)["answers"]
        grade(client, admin_headers, answered, question, [
            one(answer, 90, "correct") if writers[answer["id"]] == AIS[1] else one(answer, 40, "wrong") for answer in answers])
    found = call(client, admin_headers, answered, "/grades/results")
    assert (found["left"], found["questions"], found["graded_by"]) == (0, 2, "people")
    assert (found["ais"][0]["name"], found["ais"][0]["score"], found["ais"][0]["verdicts"]["correct"]) == (AIS[1], 90, 1)
    # Two questions are too few to call the others worse.
    assert all(ai["equal_to_first"] for ai in found["ais"][1:])


def test_answers_from_elsewhere_are_not_replaced_once_graded(client, admin_headers, ais):
    source = paper(client, admin_headers)
    ids = [entry["id"] for entry in questions(client, admin_headers, source)]

    def send(text, expect=200):
        return call(client, admin_headers, source, "/drafts/file", expect, "POST", data={"name": "Our own AI"},
                    files={"drafts_file": ("a.csv", table([["id", "answer"], *([identifier, text] for identifier in ids)]))})

    assert send("First")["ready"] == 2
    send("Second")
    answer = item(client, admin_headers, source, ids[0])["answers"][0]
    grade(client, admin_headers, source, ids[0], [one(answer)])
    send("Second")
    send("Third", 409)
    call(client, admin_headers, source, "/drafts/file", 422, "POST", data={"name": "x"},
         files={"drafts_file": ("a.csv", table([["id", "answer"], ["none", "text"]]))})


def test_a_table_of_answers_may_name_the_questions_by_their_words(client, admin_headers, ais):
    seen = call(client, admin_headers, paper(client, admin_headers), "/drafts/file", method="POST", data={"name": "Ours"},
                files={"drafts_file": ("a.csv", table([["question", "answer"], ["What are the two truths? ", "Two."]]))})
    assert (seen["ready"], seen["files"][0]["question"]) == (1, "What are the two truths?")


def test_new_questions_and_deleting_remove_the_grades(client, admin_headers, answered, db):
    question = questions(client, admin_headers, answered)[0]["id"]
    grade(client, admin_headers, answered, question, [one(item(client, admin_headers, answered, question)["answers"][0])])
    call(client, admin_headers, answered, "/questions", method="POST", files={"questions_file": ("q.jsonl", jsonl({"question": "New?"}))})
    assert db.query(AnswerGrade).count() == db.query(Draft).count() == 0
    assert client.delete(f"{ROOT}/{answered['id']}", headers=admin_headers).status_code < 300


def test_others_need_their_own_key_to_have_questions_answered(client, user_headers, ais):
    source = paper(client, user_headers)
    assert call(client, user_headers, source, "/drafts/options")["payer"] is None
    start(client, user_headers, source, model_ids=AIS, max_usd=float(Decimal(5)), expect=402)
