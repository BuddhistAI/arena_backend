"""Question source details: an evaluation says where its questions come from
(tradition, monastery, college, textbook tradition, class, exam…), and each
question may carry its text reference, topic, question type, difficulty and
marks. Voters see the source and a question's reference, topic and type;
difficulty and marks stay with the managers; the models get none of it.

OpenRouter is the in-memory ``model_gateway``.
"""
import uuid

from test_arena_challenges import openrouter, openrouter_lists  # noqa: F401
from test_platform import accept, contribute, draft, provider, publish  # noqa: F401

GOMANG = {
    "tradition": "Geluk",
    "monastery": "Drepung",
    "college": "Gomang",
    "textbook_tradition": "Jamyang Shepa",
    "subject": "Madhyamaka",
    "class_level": "Year 3",
    "texts_covered": "Madhyamakāvatāra; dGongs pa rab gsal",
    "exam_type": "Written annual exam",
    "compiled_by": "Gomang exam board",
    "year": "2024",
    "permission": "Shared by the college for this study.",
    "voter_notes": "Prefer answers that follow Gomang's textbooks.",
}


def evaluation_of(client, headers, evaluation):
    response = client.get(f"/platform/evaluations/{evaluation['id']}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def patch(client, headers, evaluation, **fields):
    return client.patch(f"/platform/evaluations/{evaluation['id']}", json=fields, headers=headers)


def test_source_details_are_saved_with_only_the_filled_in_fields(client, user_headers, provider):
    evaluation = draft(client, user_headers, source_details={"tradition": " Geluk ", "college": "", "monastery": None})

    assert evaluation["source_details"] == {"tradition": "Geluk"}
    assert evaluation_of(client, user_headers, evaluation)["source_details"] == {"tradition": "Geluk"}


def test_no_source_details_reads_as_null(client, user_headers, provider):
    assert draft(client, user_headers)["source_details"] is None


def test_source_details_can_be_changed_and_cleared_after_publishing(client, user_headers, provider):
    evaluation = publish(client, user_headers, draft(client, user_headers))

    changed = patch(client, user_headers, evaluation, source_details=GOMANG)
    assert changed.status_code == 200, changed.text
    assert changed.json()["source_details"] == GOMANG

    emptied = patch(client, user_headers, evaluation, source_details={"tradition": " "})
    assert emptied.json()["source_details"] is None

    patch(client, user_headers, evaluation, source_details=GOMANG)
    cleared = patch(client, user_headers, evaluation, source_details=None)
    assert cleared.json()["source_details"] is None


def test_a_patch_without_source_details_keeps_them(client, user_headers, provider):
    evaluation = draft(client, user_headers, source_details=GOMANG)

    assert patch(client, user_headers, evaluation, name="Renamed").json()["source_details"] == GOMANG


def test_unknown_or_too_long_source_details_are_refused(client, user_headers, provider):
    evaluation = draft(client, user_headers)

    assert patch(client, user_headers, evaluation, source_details={"abbot": "x"}).status_code == 422
    assert patch(client, user_headers, evaluation, source_details={"college": "x" * 201}).status_code == 422
    assert patch(client, user_headers, evaluation, source_details={"voter_notes": "x" * 4001}).status_code == 422


def test_question_details_reach_voters_but_not_models(client, user_headers, provider, db):
    from models.arena_question import ArenaQuestion

    evaluation = publish(client, user_headers, draft(client, user_headers, source_details=GOMANG))
    entry = contribute(client, user_headers, evaluation, {
        "id": "q1", "input": "Explain the two truths.", "reference": "Private reference.",
        "details": {"text_reference": "Madhyamakāvatāra 6.23", "topic": "Two truths", "question_type": "explanation",
                    "difficulty": "hard", "marks": "10"},
    })
    assert entry["cases"][0]["details"] == {"text_reference": "Madhyamakāvatāra 6.23", "topic": "Two truths",
                                            "question_type": "explanation", "difficulty": "hard", "marks": 10}
    accept(client, user_headers, entry)

    question = db.query(ArenaQuestion).filter_by(arena_challenge_id=uuid.UUID(evaluation["arena_id"])).one()
    assert question.details == {"text_reference": "Madhyamakāvatāra 6.23", "topic": "Two truths", "question_type": "explanation"}

    started = client.post("/arena/battles", json={"arena_challenge_id": evaluation["arena_id"]}, headers=user_headers)
    assert started.status_code == 202, started.text
    battle = client.get(f"/arena/battles/{started.json()['id']}", headers=user_headers).json()
    assert battle["question_details"] == question.details
    assert "Madhyamakāvatāra" not in battle["input_text"] and "Two truths" not in battle["input_text"]


def test_a_csv_gives_question_details_as_columns(client, user_headers, provider):
    evaluation = draft(client, user_headers)
    csv = "id,input,text_reference,topic,question_type,difficulty,marks\nq1,Define emptiness.,MMK 24.18,Emptiness,definition,easy,5\nq2,What is a mind?,,,,,\n"

    response = client.post(f"/platform/evaluations/{evaluation['id']}/contributions",
                           files={"file": ("cases.csv", csv.encode(), "text/csv")}, headers=user_headers)

    assert response.status_code == 201, response.text
    first, second = response.json()["cases"]
    assert first["details"] == {"text_reference": "MMK 24.18", "topic": "Emptiness", "question_type": "definition",
                                "difficulty": "easy", "marks": 5}
    assert "details" not in second


def dataset_cases(db, evaluation, version):
    from models.platform import DatasetVersion
    return db.query(DatasetVersion).filter_by(evaluation_id=uuid.UUID(evaluation["id"]), version=version).one().cases


def test_details_added_to_an_accepted_question_update_it_in_a_new_version(client, user_headers, provider, db):
    from models.arena_question import ArenaQuestion

    evaluation = publish(client, user_headers, draft(client, user_headers))
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": "Explain the two truths."}))
    reviewed = accept(client, user_headers, contribute(client, user_headers, evaluation,
                                                       {"id": "q1", "input": "Explain the two truths.", "topic": "Two truths", "marks": 5}))

    assert reviewed["dataset_version"] == 2
    assert dataset_cases(db, evaluation, 1) == [{"id": "q1", "input": "Explain the two truths."}]
    assert dataset_cases(db, evaluation, 2) == [{"id": "q1", "input": "Explain the two truths.", "details": {"topic": "Two truths", "marks": 5}}]
    questions = db.query(ArenaQuestion).filter_by(arena_challenge_id=uuid.UUID(evaluation["arena_id"])).all()
    assert [(q.number, q.details) for q in questions] == [(1, {"topic": "Two truths"})]


def test_a_question_sent_again_without_details_keeps_them(client, user_headers, provider, db):
    evaluation = publish(client, user_headers, draft(client, user_headers))
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": "Q?", "topic": "Emptiness"}))
    again = contribute(client, user_headers, evaluation, {"id": "q1", "input": "Q?"})

    response = client.post(f"/platform/contributions/{again['id']}/review", json={"decision": "accepted"}, headers=user_headers)

    assert response.status_code == 409
    assert dataset_cases(db, evaluation, 1)[0]["details"] == {"topic": "Emptiness"}


def test_an_accepted_question_text_still_cannot_change_under_its_id(client, user_headers, provider):
    evaluation = publish(client, user_headers, draft(client, user_headers))
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": "Q?"}))
    changed = contribute(client, user_headers, evaluation, {"id": "q1", "input": "A different question?", "topic": "Emptiness"})

    response = client.post(f"/platform/contributions/{changed['id']}/review", json={"decision": "accepted"}, headers=user_headers)

    assert response.status_code == 409


def test_a_question_with_the_same_text_under_a_new_id_updates_what_voters_see(client, user_headers, provider, db):
    from models.arena_question import ArenaQuestion

    evaluation = publish(client, user_headers, draft(client, user_headers))
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": "Explain the two truths."}))
    accept(client, user_headers, contribute(client, user_headers, evaluation,
                                            {"id": "q1-v2", "input": "Explain the two truths.", "topic": "Two truths"}))

    questions = db.query(ArenaQuestion).filter_by(arena_challenge_id=uuid.UUID(evaluation["arena_id"])).all()
    assert [(q.number, q.details) for q in questions] == [(1, {"topic": "Two truths"})]


def test_invalid_question_details_are_refused(client, user_headers, provider):
    evaluation = draft(client, user_headers)
    for details in ({"question_type": "riddle"}, {"difficulty": "impossible"}, {"marks": "ten"}, {"marks": -1},
                    {"marks": True}, {"topic": "x" * 201}, {"topic": 5}, {"author": "x"}):
        response = client.post(f"/platform/evaluations/{evaluation['id']}/contributions",
                               files={"file": ("cases.jsonl", f'{{"id":"q1","input":"Q?","details":{__import__("json").dumps(details)}}}'.encode(), "application/jsonl")},
                               headers=user_headers)
        assert response.status_code == 422, (details, response.text)


def test_a_new_version_keeps_the_source_details(client, user_headers, provider):
    evaluation = publish(client, user_headers, draft(client, user_headers, source_details=GOMANG))
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": "Explain the two truths."}))

    response = client.post(f"/platform/evaluations/{evaluation['id']}/next-version", headers=user_headers)

    assert response.status_code in (200, 201), response.text
    assert evaluation_of(client, user_headers, response.json())["source_details"] == GOMANG
