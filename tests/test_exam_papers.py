"""The questions of exam papers: administrators save them once per paper, then
start evaluations from them. The questions never become open to everyone."""
import json

import pytest

from arena_setup import openrouter, openrouter_lists  # noqa: F401
from test_platform import MODELS, JUDGE, draft, provider, publish  # noqa: F401

FIRST = {"text": "སྙིང་རྗེ་གསུམ་གྱི་དམིགས་རྣམ་ངོས་བཟུང་།"}
SECOND = {"text": "ཕྲད་དང་རྣམ་དབྱེ་གཉིས་ཀྱི་ཁྱད་པར་བྲིས།", "section": "བརྡ་སྤྲོད།"}


def save(client, headers, paper_id, *questions, base_version=0, checked=True):
    return client.put(f"/platform/exam-papers/{paper_id}", headers=headers,
                      json={"base_version": base_version, "checked": checked, "questions": list(questions)})


def create(client, headers, exam_papers, **changes):
    setup = dict(name="Dzongsar: 2 exam papers", task="question_answer", input_language="bo", output_language="bo",
                 methods=["human"], participant_access="team", prompt="Answer the question.", model_ids=MODELS)
    setup.update(changes)
    return client.post("/platform/evaluations/with-inputs", headers=headers,
                       data={"setup": json.dumps(setup), "exam_papers": exam_papers})


@pytest.fixture
def two_papers(client, admin_headers):
    assert save(client, admin_headers, "BB-089", FIRST, SECOND).status_code == 200
    assert save(client, admin_headers, "BB-090", SECOND, checked=False).status_code == 200


def test_each_save_is_a_new_version_and_the_newest_counts(client, admin_headers):
    empty = client.get("/platform/exam-papers/BB-089", headers=admin_headers).json()
    assert (empty["version"], empty["questions"]) == (0, [])

    save(client, admin_headers, "BB-089", FIRST, checked=False)
    saved = save(client, admin_headers, "BB-089", FIRST, SECOND, base_version=1).json()

    assert (saved["version"], saved["checked"]) == (2, True)
    assert client.get("/platform/exam-papers/BB-089", headers=admin_headers).json()["questions"] == [FIRST, SECOND]
    [listed] = client.get("/platform/exam-papers", headers=admin_headers).json()["items"]
    assert (listed["paper_id"], listed["version"], listed["question_count"], listed["checked"]) == ("BB-089", 2, 2, True)


def test_saving_over_someone_elses_version_is_refused(client, admin_headers):
    save(client, admin_headers, "BB-089", FIRST)

    assert save(client, admin_headers, "BB-089", SECOND).status_code == 409
    assert client.get("/platform/exam-papers/BB-089", headers=admin_headers).json()["questions"] == [FIRST]


def test_a_paper_without_questions_any_more_is_not_listed(client, admin_headers):
    save(client, admin_headers, "BB-089", FIRST)
    save(client, admin_headers, "BB-089", base_version=1)

    assert client.get("/platform/exam-papers", headers=admin_headers).json()["items"] == []


@pytest.mark.parametrize("question", [{"text": "  "}, {"text": "x" * 2001}, {"text": "x", "section": "x" * 201}, {"text": "x", "answer": "y"}])
def test_unusable_questions_are_refused(client, admin_headers, question):
    assert save(client, admin_headers, "BB-089", question).status_code == 422


def test_only_administrators_reach_the_questions(client, admin_headers, user_headers, provider, two_papers):
    for headers, status in ((user_headers, 403), ({}, 401)):
        assert client.get("/platform/exam-papers", headers=headers).status_code == status
        assert client.get("/platform/exam-papers/BB-089", headers=headers).status_code == status
        assert client.get("/platform/exam-papers/questions?papers=BB-089", headers=headers).status_code == status
        assert save(client, headers, "BB-089", FIRST, base_version=1).status_code == status
        # Without a token this older route answers 403, not 401.
        assert create(client, headers, "BB-089:1").status_code == 403
    answer = client.get("/platform/exam-papers/BB-089", headers=admin_headers)
    assert answer.headers["cache-control"] == "private, no-store"


def test_a_question_in_two_papers_is_used_once_and_keeps_both(client, admin_headers, two_papers):
    combined = client.get("/platform/exam-papers/questions?papers=BB-089,BB-090", headers=admin_headers).json()

    assert [case["input"] for case in combined["cases"]] == [FIRST["text"], SECOND["text"]]
    assert combined["repeated"] == 1
    assert combined["cases"][1]["details"] == {"topic": SECOND["section"]}
    assert combined["cases"][1]["metadata"]["exam_papers"] == [
        {"id": "BB-089", "version": 1, "question": 2}, {"id": "BB-090", "version": 1, "question": 1}]
    assert combined["papers"] == [{"id": "BB-089", "version": 1, "checked": True}, {"id": "BB-090", "version": 1, "checked": False}]


def test_papers_that_cannot_be_used_are_named(client, admin_headers, two_papers):
    response = client.get("/platform/exam-papers/questions?papers=BB-089,BB-091", headers=admin_headers)
    assert response.status_code == 422 and "BB-091" in response.json()["detail"]
    assert client.get("/platform/exam-papers/questions?papers=nonsense", headers=admin_headers).status_code == 422


def test_an_evaluation_starts_from_papers(client, admin_headers, user_headers, provider, two_papers):
    created = create(client, admin_headers, "BB-089:1,BB-090:1")
    assert created.status_code == 201, created.text
    evaluation = created.json()
    assert evaluation["exam_papers"] == [{"id": "BB-089", "version": 1}, {"id": "BB-090", "version": 1}]

    published = publish(client, admin_headers, evaluation)
    path = f"/platform/evaluations/{published['id']}"
    evidence = client.get(f"{path}/evidence?method=human", headers=admin_headers)
    assert FIRST["text"] in json.dumps(evidence.json(), ensure_ascii=False)

    # Others see that the evaluation exists, never its questions or its papers.
    for headers in (user_headers, {}):
        assert client.get(path, headers=headers).json()["exam_papers"] is None
        for address in (path, f"{path}/evidence?method=human", f"{path}/dataset", "/platform/evaluations"):
            assert FIRST["text"] not in json.dumps(client.get(address, headers=headers).json(), ensure_ascii=False)


@pytest.mark.parametrize("methods", [["human"], ["ai"]])
def test_an_evaluation_with_papers_is_never_open_to_everyone(client, admin_headers, provider, two_papers, methods):
    judging = {"judge_model_ids": [JUDGE], "rubric": "Prefer the correct answer."} if methods == ["ai"] else {}
    assert create(client, admin_headers, "BB-089:1", methods=methods, participant_access="public", **judging).status_code == 422
    assert client.get("/platform/evaluations?mine=true", headers=admin_headers).json()["total"] == 0

    evaluation = create(client, admin_headers, "BB-089:1", methods=methods, **judging).json()
    path = f"/platform/evaluations/{evaluation['id']}"
    assert client.patch(path, json={"participant_access": "public"}, headers=admin_headers).status_code == 422
    publish(client, admin_headers, evaluation)
    assert client.patch(path, json={"participant_access": "public"}, headers=admin_headers).status_code == 422

    following = client.post(f"{path}/next-version", headers=admin_headers)
    assert following.status_code == 201, following.text
    assert following.json()["exam_papers"] == evaluation["exam_papers"]
    assert client.patch(f"/platform/evaluations/{following.json()['id']}", json={"participant_access": "public"},
                        headers=admin_headers).status_code == 422


def test_papers_that_changed_since_they_were_chosen_are_refused(client, admin_headers, provider, two_papers):
    save(client, admin_headers, "BB-089", FIRST, base_version=1)

    assert create(client, admin_headers, "BB-089:1").status_code == 409
    assert create(client, admin_headers, "BB-089:2").status_code == 201


def test_papers_have_no_correct_answers_to_grade_with(client, admin_headers, provider, two_papers):
    judging = {"judge_model_ids": [JUDGE], "rubric": "Prefer the correct answer."}
    assert create(client, admin_headers, "BB-089:1", methods=["ai"], reference_mode="reference", **judging).status_code == 422
    assert create(client, admin_headers, "BB-089:1", methods=["script"]).status_code == 422
    assert create(client, admin_headers, "BB-089:1", task="translation").status_code == 422


def test_clients_cannot_set_the_papers_themselves(client, admin_headers, provider):
    evaluation = draft(client, admin_headers)
    assert client.patch(f"/platform/evaluations/{evaluation['id']}", json={"exam_papers": []}, headers=admin_headers).status_code == 422


def test_a_file_or_papers_not_both_and_not_neither(client, admin_headers, provider, two_papers):
    assert create(client, admin_headers, None).status_code == 422
    both = client.post("/platform/evaluations/with-inputs", headers=admin_headers,
                       data={"setup": "{}", "exam_papers": "BB-089:1"}, files={"inputs_file": ("q.txt", b"Question", "text/plain")})
    assert both.status_code == 422
