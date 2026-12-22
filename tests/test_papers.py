"""Exam papers, and tests in which people and an AI judge grade the same answers."""
import io
import json
import uuid
import zipfile

import pytest

from challenge_setup import category, jsonl  # noqa: F401
from test_platform import JUDGE, MODELS, drain_ai, provider  # noqa: F401

ROOT = "/platform/papers"
SHARE = dict(access="public", maker="Sera Jey", license="CC BY 4.0", rights_confirmed=True)
QUESTIONS = jsonl({"question": "What are the two truths?", "answer": "Conventional and ultimate."},
                  {"question": "Who wrote the Bodhicaryāvatāra?", "answer": "Śāntideva."})


def paper(client, headers, content=QUESTIONS, filename="q.jsonl", media=None, expect=201, **changes):
    setup = {"name": "First exam", "kind": "written", "input_language": "en", "output_language": "en", **changes}
    files = {"questions_file": (filename, content)}
    if media:
        files["media_file"] = ("media.zip", media)
    response = client.post(ROOT, headers=headers, data={"setup": json.dumps(setup)}, files=files)
    assert response.status_code == expect, response.text
    return response.json()


def fields(source, **changes):
    return {"paper_id": source["id"], "name": "A test", "task": "other", "input_language": "xx", "output_language": "xx",
            "methods": ["human", "ai"], "participant_access": "public", "prompt": "Answer the question.",
            "model_ids": MODELS, "judge_model_ids": [JUDGE], "rubric": "Prefer accurate answers.", **changes}


def start(client, headers, source, expect=201, **changes):
    response = client.post("/platform/evaluations", headers=headers, json=fields(source, **changes))
    assert response.status_code == expect, response.text
    return response.json()


def publish(client, headers, test, expect=200):
    response = client.post(f"/platform/evaluations/{test['id']}/publish", headers=headers)
    assert response.status_code == expect, response.text
    return response.json()


def run(client, headers, test, **changes):
    response = client.post(f"/platform/evaluations/{test['id']}/runs", headers=headers, json={"budget_usd": 1, "max_pairs": 1, **changes})
    assert response.status_code == 202, response.text
    return response.json()


def grade(client, headers, test):
    return client.post("/arena/battles", headers=headers, json={"arena_challenge_id": test["arena_id"]})


def test_a_private_paper_is_only_there_for_its_owner_and_administrators(client, user_headers, admin_headers, make_user, headers_for):
    mine = paper(client, user_headers)
    other = headers_for(make_user())
    assert mine["access"] == "private" and mine["question_count"] == 2 and mine["has_key"]
    assert mine["questions"][0]["answer"] == "Conventional and ultimate."
    for headers in ({}, other):
        assert client.get(f"{ROOT}/{mine['id']}", headers=headers).status_code == 404
        assert client.get(ROOT, headers=headers).json()["items"] == []
    assert client.get(f"{ROOT}/{mine['id']}", headers=admin_headers).status_code == 200
    # Its id does not help either.
    assert client.post("/platform/evaluations", headers=other, json=fields(mine)).status_code == 404
    for method, path in (("PATCH", ""), ("DELETE", ""), ("POST", "/questions")):
        extra = {"json": {"name": "Mine now"}} if method == "PATCH" else {"files": {"questions_file": ("q.txt", b"x")}} if path else {}
        assert client.request(method, f"{ROOT}/{mine['id']}{path}", headers=other, **extra).status_code == 404


def test_sharing_needs_credit_license_and_permission_and_never_shows_the_answers(client, user_headers, make_user, headers_for):
    paper(client, user_headers, access="public", expect=422)
    mine = paper(client, user_headers)
    path = f"{ROOT}/{mine['id']}"
    assert client.patch(path, headers=user_headers, json={"access": "public"}).status_code == 422
    assert client.get(path, headers=user_headers).json()["access"] == "private"
    assert client.patch(path, headers=user_headers, json=SHARE).json()["access"] == "public"
    other = headers_for(make_user())
    for headers in ({}, other):
        shown = client.get(path, headers=headers).json()
        assert shown["maker"] == "Sera Jey" and shown["has_key"] and not shown["can_manage"]
        assert shown["questions"] == [{"id": item["id"], "input": item["input"]} for item in mine["questions"]]
        assert "Śāntideva" not in json.dumps(client.get(ROOT, headers=headers).json(), ensure_ascii=False)
        assert shown["grading"] == {"human": True, "ai": True, "program": False, "gemba": False, "key_for_judge": False}
    assert client.patch(path, headers=other, json={"name": "Mine now"}).status_code == 403


def test_someone_elses_test_of_a_shared_paper_holds_no_correct_answers(client, user_headers, make_user, headers_for, provider, db):  # noqa: F811
    from models.platform import DatasetVersion

    shared = paper(client, user_headers, **SHARE)
    other = headers_for(make_user())
    start(client, other, shared, reference_mode="reference", expect=422)
    test = start(client, other, shared)
    assert test["paper"] == {"id": shared["id"], "name": "First exam", "version": 1}
    # The kind of work and the languages come from the paper.
    assert (test["task"], test["input_language"]) == ("question_answer", "en")
    stored = db.query(DatasetVersion).filter_by(evaluation_id=uuid.UUID(test["id"])).one()
    assert all("reference" not in case for case in stored.cases)
    path = f"/platform/evaluations/{test['id']}"
    assert client.patch(path, headers=other, json={"reference_mode": "reference"}).status_code == 422
    assert client.patch(path, headers=other, json={"task": "translation"}).status_code == 422
    # A paper that is private again is not named to other people.
    client.patch(f"{ROOT}/{shared['id']}", headers=user_headers, json={"access": "private"})
    assert client.get(path, headers=other).json()["paper"] is None


def test_ais_with_different_instructions_can_be_tested_with_a_paper(client, user_headers, provider, db):  # noqa: F811
    """The longer form ("Test a skill") sends a paper and an own setting for each AI."""
    from models.platform import DatasetVersion

    mine = paper(client, user_headers)
    cards = [{"model_id": MODELS[0], "name": "Plain"}, {"model_id": MODELS[0], "name": "Taught", "prompt": "Quote the root text."}]
    test = start(client, user_headers, mine, methods=["human"], judge_model_ids=[], rubric=None, model_ids=[MODELS[0]], configurations=cards)
    assert test["paper"]["id"] == mine["id"] and test["task"] == "question_answer"
    assert [card["name"] for card in test["configurations"]] == ["Plain", "Taught"]
    stored = db.query(DatasetVersion).filter_by(evaluation_id=uuid.UUID(test["id"])).one()
    assert [case["input"] for case in stored.cases] == [item["input"] for item in mine["questions"]]


def test_changing_or_deleting_a_paper_leaves_its_tests_alone(client, user_headers, provider, db):  # noqa: F811
    from models.platform import Paper

    mine = paper(client, user_headers)
    test = start(client, user_headers, mine)
    changed = client.post(f"{ROOT}/{mine['id']}/questions", headers=user_headers, files={"questions_file": ("q.txt", b"One new question")})
    assert changed.status_code == 200 and changed.json()["version"] == 2 and not changed.json()["has_key"]
    assert [(item["id"], item["paper_version"]) for item in changed.json()["tests"]] == [(test["id"], 1)]
    assert client.delete(f"{ROOT}/{mine['id']}", headers=user_headers).status_code == 204
    assert client.get(f"{ROOT}/{mine['id']}", headers=user_headers).status_code == 404
    assert db.get(Paper, uuid.UUID(mine["id"])).cases == []
    kept = client.get(f"/platform/evaluations/{test['id']}", headers=user_headers).json()
    assert kept["dataset_case_count"] == 2 and kept["paper"] is None


def test_older_versions_stay_with_the_owner_until_the_paper_is_deleted(client, user_headers, admin_headers, make_user, headers_for, db):
    from models.platform import PaperVersion

    mine = paper(client, user_headers, **SHARE)
    path = f"{ROOT}/{mine['id']}"
    assert mine["versions"] == []
    replace = lambda content, **data: client.post(f"{path}/questions", headers=user_headers, files={"questions_file": ("q.txt", content)}, data=data)  # noqa: E731
    changed = replace(b"One new question", note=" Shorter ").json()
    assert [(item["version"], item["question_count"], item["has_key"], item["note"]) for item in changed["versions"]] == [(2, 1, False, "Shorter"), (1, 2, True, "")]
    # The same questions, or a broken file, make no version.
    assert replace(b"One new question").status_code == 409
    assert replace(b"Same\nSame").status_code == 422
    assert replace(b"x", note="n" * 501).status_code == 422
    assert [item["version"] for item in replace(b"Third").json()["versions"]] == [3, 2, 1]
    for headers in (user_headers, admin_headers):
        old = client.get(f"{path}/versions/1", headers=headers).json()
        assert old == {"version": 1, "questions": mine["questions"]}
    assert client.get(f"{path}/versions/9", headers=user_headers).status_code == 404
    # A shared paper shows other people its present questions only.
    other = headers_for(make_user())
    assert client.get(path, headers=other).json()["versions"] == []
    assert client.get(f"{path}/versions/1", headers=other).status_code == 403
    assert client.get(f"{path}/versions/1").status_code in (401, 403)
    client.patch(path, headers=user_headers, json={"access": "private"})
    assert client.get(f"{path}/versions/1", headers=other).status_code == 404
    assert client.delete(path, headers=user_headers).status_code == 204
    assert client.get(f"{path}/versions/1", headers=user_headers).status_code == 404
    assert db.query(PaperVersion).count() == 0


@pytest.mark.parametrize("content, filename, message", [
    (b"Same\nSame", "q.txt", "Questions 1 and 2 are the same"),
    (("x" * 2001).encode(), "q.txt", "Case 1"),
    (b"question\n", "q.csv", "between 1 and 1,000"),
    (b"\xff\xfe\x00", "q.txt", "UTF-8"),
    (b"x", "q.xlsx", "Use a .csv"),
])
def test_a_question_file_with_a_problem_says_which(client, user_headers, content, filename, message):
    assert message in json.dumps(paper(client, user_headers, content, filename, expect=422))
    assert client.get(ROOT, headers=user_headers).json()["items"] == []


def test_letter_choices_are_graded_by_a_program_and_only_for_their_maker(client, user_headers, make_user, headers_for, category, storage, provider):  # noqa: F811
    paper(client, user_headers, b"question,answer\nWhich one?,", "q.csv", kind="letters", expect=422)
    mine = paper(client, user_headers, b"Question,A,B,Correct answer\nWhich one?,This,That,A\nAnd now?,This,That,B\n", "q.csv", kind="letters", **SHARE)
    assert mine["questions"][0]["input"] == "Which one?\nA. This\nB. That"
    assert mine["grading"]["program"] and not mine["grading"]["human"]
    start(client, user_headers, mine, methods=["human"], expect=422)
    other = headers_for(make_user())
    assert "Only its maker" in start(client, other, mine, methods=["script"], expect=422)["detail"]
    test = start(client, user_headers, mine, methods=["script"], model_ids=[], judge_model_ids=[], prompt=None, rubric=None)
    assert test["benchmark_id"] and test["scorer"]["name"] == "mcq_accuracy"
    assert publish(client, user_headers, test)["status"] == "published"


def test_page_images_need_their_zip_file(client, user_headers, category, storage):  # noqa: F811
    table = "file,answer\npage1.png,བཀྲ་ཤིས།\n".encode()
    fields_ = dict(content=table, filename="q.csv", kind="pages", input_language="bo", output_language="bo")
    paper(client, user_headers, expect=422, **fields_)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("page1.png", b"image")
    mine = paper(client, user_headers, media=archive.getvalue(), **fields_)
    assert mine["task"] == "ocr"
    test = start(client, user_headers, mine, methods=["script"], model_ids=[], judge_model_ids=[], prompt=None, rubric=None)
    assert test["scorer"] == {"name": "cer", "params": {"language": "bo"}}
    assert all("private" in key for key in storage.objects)
    key = next(key for key in storage.objects if "papers" in key)
    client.delete(f"{ROOT}/{mine['id']}", headers=user_headers)
    assert key not in storage.objects


def test_a_program_is_for_kinds_of_work_that_follow_rules(client, user_headers, category, storage, provider):  # noqa: F811
    script = dict(methods=["script"], model_ids=[], judge_model_ids=[], prompt=None, rubric=None)
    start(client, user_headers, paper(client, user_headers), expect=422, **script)
    correction = paper(client, user_headers, kind="other", task="text_correction")
    assert correction["grading"]["program"] and correction["grading"]["human"]
    translation = paper(client, user_headers, kind="translations", input_language="zh", output_language="fr")
    assert not translation["grading"]["program"] and translation["grading"]["gemba"]
    start(client, user_headers, translation, expect=422, **script)
    scored = start(client, user_headers, translation, scorer={"name": "gemba_da", "params": {}}, **script)
    assert scored["scorer"]["name"] == "gemba_da"
    assert (scored["scorer"]["params"]["source_language"], scored["scorer"]["params"]["target_language"]) == ("Chinese", "French")
    start(client, user_headers, correction, methods=["human", "script"], expect=422)


def test_people_and_the_ai_judge_grade_the_same_answers(client, user_headers, make_user, headers_for, provider, clock, db):  # noqa: F811
    from models import Battle
    from models.funding import Charge

    test = publish(client, user_headers, start(client, user_headers, paper(client, user_headers), reference_mode="reference"))
    assert test["methods"] == ["human", "ai"] and test["shared_answers"] and not test["answers_ready"]
    assert provider.calls == []  # Nothing is translated or answered yet.
    person = make_user()
    grader = headers_for(person)
    refused = grade(client, grader, test)
    assert refused.status_code == 409 and "not answered yet" in refused.json()["detail"]
    # The questions are fixed.
    path = f"/platform/evaluations/{test['id']}"
    added = client.post(path + "/contributions", headers=user_headers, data={"text": "Another question"})
    assert added.status_code == 409

    first = run(client, user_headers, test)
    drain_ai(provider, clock)
    done = client.get(path, headers=user_headers).json()
    assert done["answers_ready"]
    # All answers exist, although only one pair was judged.
    assert client.get(f"/platform/runs/{first['id']}", headers=user_headers).json()["answer_count"] == 4
    calls = len(provider.calls)

    seen = {}
    for _ in range(2):
        started = grade(client, grader, test)
        assert started.status_code == 202 and started.json()["status"] == "ready", started.text
        battle = db.get(Battle, uuid.UUID(started.json()["id"]))
        seen[battle.input_text] = {battle.model_a: battle.output_a, battle.model_b: battle.output_b}
        voted = client.post(f"/arena/battles/{battle.id}/vote", headers=grader, json={"result": "a"}).json()
        assert voted["status"] == "voted" and voted["names_hidden"] and voted["model_a"] is None
    assert len(provider.calls) == calls and db.query(Charge).filter(Charge.battle_id.isnot(None)).count() == 0
    from models.platform import AiAnswer
    saved = {}
    for answer in db.query(AiAnswer).filter_by(run_id=uuid.UUID(first["id"])):
        saved.setdefault(answer.input_id, {})[answer.model_id] = answer.output
    assert sorted(map(str, seen.values())) and {json.dumps(v, sort_keys=True) for v in seen.values()} <= {json.dumps(v, sort_keys=True) for v in saved.values()}

    # Two results, side by side.
    results = client.get(path, headers=grader).json()["method_results"]
    assert [(item["method"], item["result_summary"]["comparison_count"]) for item in results] == [("human", 2), ("ai", 1)]

    # While it is open, a grader sees no saved answer, choice or correct answer.
    hidden = client.get(path + "/evidence?method=ai", headers=grader).json()
    assert hidden["withheld_until_closed"] and hidden["items"] == [] and hidden["methodology"] is None
    assert client.get(path + "/evidence?method=ai", headers={}).json()["items"] == []
    detail = client.get(f"/platform/runs/{first['id']}", headers=grader).json()
    assert detail["details_withheld"] and detail["comparisons"] == []
    case = client.get(path + "/evidence?method=ai", headers=user_headers).json()["items"][0]["id"]
    owner = client.get(f"{path}/evidence?method=ai&case_id={case}", headers=user_headers).json()
    assert owner["reference"] and len(owner["answers"]) == 2

    # A second judge run uses the same answers, with other pairs.
    second = run(client, user_headers, test, max_pairs=2)
    assert second["source_run_id"] == first["id"] and second["total_pairs"] == 2
    drain_ai(provider, clock)
    assert {call.model_id for call in provider.calls[calls:]} == {JUDGE}

    # Closed: graders see the answers and choices, but not the correct
    # answers, nor the judge's reasons, which can repeat them.
    assert client.patch(path, headers=user_headers, json={"status": "archived"}).status_code == 200
    judged = client.get(f"/platform/runs/{second['id']}", headers=grader).json()["comparisons"]
    assert judged and all(item["reason"] is None and item["verdict"] for row in judged for item in row["judgements"])
    opened = client.get(f"{path}/evidence?method=ai&case_id={case}", headers=grader).json()
    assert opened["reference"] is None and len(opened["answers"]) == 2
    assert "Conventional and ultimate." not in json.dumps([judged, opened])
    assert client.get(f"/arena/battles/{battle.id}", headers=grader).json()["model_a"]


def test_an_empty_answer_is_not_given_to_people(client, user_headers, provider, clock):  # noqa: F811
    from ports.model_gateway import ModelGatewayNoVisibleAnswer  # noqa: F401
    test = publish(client, user_headers, start(client, user_headers, paper(client, user_headers)))
    provider.script(MODELS[0], output="   ")
    run(client, user_headers, test)
    drain_ai(provider, clock)
    response = grade(client, user_headers, test)
    assert response.status_code == 503, response.text


def test_what_could_never_run_is_refused_before_the_test_starts(client, user_headers, provider, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PLATFORM_AI_USER_DAILY_BUDGET_USD", "100")
    monkeypatch.setenv("PLATFORM_AI_MAX_RUN_BUDGET_USD", "100")
    many = "\n".join(f"Question {number}" for number in range(1000)).encode()
    long_paper = paper(client, user_headers, many, "q.txt")
    from arena_setup import openrouter_lists
    openrouter_lists(provider, {model: model for model in [*MODELS, "third/model", JUDGE]})
    test = start(client, user_headers, long_paper, model_ids=[*MODELS, "third/model"])
    assert "Choose fewer AIs or a shorter paper" in publish(client, user_headers, test, expect=422)["detail"]
    assert client.patch(f"/platform/evaluations/{test['id']}", headers=user_headers, json={"model_ids": MODELS}).status_code == 200
    assert publish(client, user_headers, test)["status"] == "published"
    linked = start(client, user_headers, long_paper, prompt=None, skill_url="https://github.com/a/b")
    assert "Skills" in publish(client, user_headers, linked, expect=422)["detail"]


def test_a_test_that_stops_half_way_can_start_again(client, user_headers, provider, clock):  # noqa: F811
    test = publish(client, user_headers, start(client, user_headers, paper(client, user_headers)))
    first = run(client, user_headers, test, budget_usd=0.000001)
    drain_ai(provider, clock)
    assert client.get(f"/platform/runs/{first['id']}", headers=user_headers).json()["status"] == "budget_exhausted"
    assert not client.get(f"/platform/evaluations/{test['id']}", headers=user_headers).json()["answers_ready"]
    run(client, user_headers, test)
    drain_ai(provider, clock)
    assert client.get(f"/platform/evaluations/{test['id']}", headers=user_headers).json()["answers_ready"]


def test_answers_that_people_still_grade_cannot_be_read_through_another_test(client, user_headers, provider, clock):  # noqa: F811
    source = paper(client, user_headers)
    both = publish(client, user_headers, start(client, user_headers, source))
    only_ai = publish(client, user_headers, start(client, user_headers, source, methods=["ai"]))
    answers = run(client, user_headers, both)
    drain_ai(provider, clock)
    path = f"/platform/evaluations/{only_ai['id']}"
    body = {"budget_usd": 1, "max_pairs": 1, "source_run_id": answers["id"]}
    assert client.get(path + "/reusable-runs", headers=user_headers).json()["items"] == []
    assert client.post(path + "/runs", headers=user_headers, json=body).status_code == 422
    # Nor may a test that people grade borrow answers that are open elsewhere.
    own = run(client, user_headers, only_ai, generate_all_answers=True)
    drain_ai(provider, clock)
    second = publish(client, user_headers, start(client, user_headers, source))
    assert client.post(f"/platform/evaluations/{second['id']}/runs", headers=user_headers,
                       json={**body, "source_run_id": own["id"]}).status_code == 422
    # Once the test is closed, its answers can be used.
    client.patch(f"/platform/evaluations/{both['id']}", headers=user_headers, json={"status": "archived"})
    assert client.post(path + "/runs", headers=user_headers, json=body).status_code == 202


def test_answers_that_cost_too_much_are_refused_before_the_test_starts(client, user_headers, provider, monkeypatch):  # noqa: F811
    test = start(client, user_headers, paper(client, user_headers))
    monkeypatch.setenv("PLATFORM_AI_USER_DAILY_BUDGET_USD", "0.0000001")
    assert "would cost about" in publish(client, user_headers, test, expect=422)["detail"]


def test_long_texts_need_a_key_for_a_program(client, user_headers):
    long_text = {"input": "x" * 3000}
    paper(client, user_headers, jsonl(long_text), kind="other", task="segmentation", expect=422)
    spans = [{"start": 0, "end": 10, "tag": "part"}]
    made = paper(client, user_headers, jsonl({**long_text, "reference": spans}), kind="other", task="segmentation")
    assert made["grading"]["program"] and not made["grading"]["human"] and not made["grading"]["key_for_judge"]
