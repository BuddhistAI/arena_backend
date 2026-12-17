"""Studio human voting keeps every question and answer in Tibetan and English.

The in-memory ``model_gateway`` translates by answering
``"<model> translation of: <text>"`` unless scripted otherwise.
"""
import datetime
from decimal import Decimal

import pytest

from models.arena_question import ArenaQuestion
from models.funding import Charge, PredictionJob
from service.translation import ANSWER_IN_ENGLISH, ANSWER_PROMPT, DEFAULT_TRANSLATION_MODEL, QUESTION_INTO_TIBETAN_PROMPT, QUESTION_PROMPT
from test_battle_start import read_battle
from test_funding import funded  # noqa: F401  (fixture)
from test_platform import MODELS, accept, contribute, draft, provider, publish  # noqa: F401
from test_platform_evidence import reset_limit  # noqa: F401

TRANSLATOR = DEFAULT_TRANSLATION_MODEL
TIBETAN = "སྟོང་པ་ཉིད་ཅི་ཡིན།"
ENGLISH = "What is emptiness?"


@pytest.fixture(autouse=True)
def default_translator(monkeypatch):
    monkeypatch.delenv("ARENA_TRANSLATION_MODEL", raising=False)


def translated(text):
    return f"{TRANSLATOR} translation of: {text}"


def study(client, headers, *inputs, **changes):
    evaluation = publish(client, headers, draft(client, headers, **changes))
    accept(client, headers, contribute(client, headers, evaluation,
        *[{"id": f"q{i}", "input": text} for i, text in enumerate(inputs, 1)]))
    return evaluation


def start(client, headers, evaluation):
    return client.post("/arena/battles", json={"arena_challenge_id": evaluation["arena_id"]}, headers=headers)


def vote(client, headers, worker, evaluation, result="a"):
    response = start(client, headers, evaluation)
    assert response.status_code == 202, response.text
    worker.drain()
    path = f"/arena/battles/{response.json()['id']}"
    assert client.post(path + "/vote", json={"result": result}, headers=headers).status_code == 200
    return read_battle(client, headers, response.json()["id"])


def evidence(client, headers, evaluation, **params):
    response = client.get(f"/platform/evaluations/{evaluation['id']}/evidence", params={"method": "human", **params}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def translate(client, headers, evaluation):
    return client.post(f"/platform/evaluations/{evaluation['id']}/translate-questions", headers=headers)


@pytest.mark.parametrize("language,text,prompt", [("bo", TIBETAN, QUESTION_PROMPT), ("en", ENGLISH, QUESTION_INTO_TIBETAN_PROMPT)])
def test_questions_and_answers_are_stored_and_shown_in_both_languages(
    client, user_headers, provider, battle_worker, language, text, prompt
):
    evaluation = study(client, user_headers, text, input_language=language, output_language=language)
    item = evidence(client, user_headers, evaluation)["items"][0]
    in_english, in_tibetan = (translated(text), text) if language == "bo" else (text, translated(text))
    assert (item["input"], item["input_en"], item["input_bo"], item["translation"]) == (text, in_english, in_tibetan, "done")
    assert [call.system for call in provider.calls] == [prompt]

    battle = vote(client, user_headers, battle_worker, evaluation)

    assert (battle["input_text"], battle["source_text"]) == (in_english, in_tibetan)
    answers = [call for call in provider.calls if call.model_id in MODELS]
    assert all(call.user == in_english and call.system.endswith(ANSWER_IN_ENGLISH) for call in answers)
    detail = evidence(client, user_headers, evaluation, case_id="q1")
    assert detail["battle_count"] == 1
    shown = detail["battles"][0]
    assert shown["result"] == "a" and not shown["translation_failed"]
    for side in "ab":
        assert shown[side]["en"] == battle[f"output_{side}"]
        assert shown[side]["bo"] == battle[f"output_{side}_translated"] == translated(battle[f"output_{side}"])
        assert shown[side]["model_id"] in MODELS


def test_publishing_a_draft_with_questions_translates_them(client, user_headers, provider, db):
    from test_creation_plan import CREATE, setup
    created = client.post(CREATE, data=setup(input_language="bo"), files={"inputs_file": ("q.txt", TIBETAN.encode())}, headers=user_headers)
    assert not provider.calls  # nothing before it is published
    publish(client, user_headers, created.json())
    assert db.query(ArenaQuestion).one().text_en == translated(TIBETAN)


def test_only_the_owner_and_admins_see_the_answers(client, user_headers, admin_headers, provider, battle_worker, make_user, headers_for):
    evaluation = study(client, user_headers, TIBETAN, input_language="bo")
    vote(client, user_headers, battle_worker, evaluation)
    other = headers_for(make_user(name="voter"))
    for headers in (other, None):
        detail = evidence(client, headers, evaluation, case_id="q1")
        assert detail["input_en"] and "battles" not in detail and "translation_error" not in detail
    assert evidence(client, admin_headers, evaluation, case_id="q1")["battles"]
    assert translate(client, other, evaluation).status_code in (403, 404)


def test_answers_not_voted_on_yet_are_not_shown(client, user_headers, provider, battle_worker):
    evaluation = study(client, user_headers, TIBETAN, input_language="bo")
    assert start(client, user_headers, evaluation).status_code == 202
    battle_worker.drain()
    assert evidence(client, user_headers, evaluation, case_id="q1")["battles"] == []


@pytest.mark.parametrize("changes", [dict(task="translation"), dict(input_language="zh"), dict(methods=["ai"])])
def test_other_challenges_are_not_translated(client, user_headers, provider, changes):
    evaluation = study(client, user_headers, ENGLISH, **changes)
    assert not provider.calls
    assert translate(client, user_headers, evaluation).status_code == 422


def test_a_failed_translation_is_reported_and_retried(client, user_headers, provider):
    provider.script(TRANSLATOR, fail="overloaded")
    evaluation = study(client, user_headers, TIBETAN, input_language="bo")
    listing = evidence(client, user_headers, evaluation)
    assert listing["items"][0]["translation"] == "failed" and listing["untranslated_count"] == 1
    assert "overloaded" in evidence(client, user_headers, evaluation, case_id="q1")["translation_error"]
    provider.script(TRANSLATOR, output=ENGLISH)
    assert translate(client, user_headers, evaluation).json() == {"translating": 1}
    listing = evidence(client, user_headers, evaluation, q="EMPTINESS")
    assert listing["items"][0]["input_en"] == ENGLISH and listing["untranslated_count"] == 0
    assert translate(client, user_headers, evaluation).json() == {"translating": 0}


def test_an_older_challenge_is_translated_on_request_and_its_old_answers_still_show(
    client, user_headers, provider, battle_worker, db
):
    evaluation = study(client, user_headers, TIBETAN, input_language="bo")
    db.query(ArenaQuestion).update({"text_en": None, "translated_by": None})
    db.commit()
    provider.script(MODELS[0], output="སྟོང་པ་ཉིད་ནི་ (emptiness) རང་བཞིན་མེད་པའོ།")
    vote(client, user_headers, battle_worker, evaluation)
    shown = evidence(client, user_headers, evaluation, case_id="q1")["battles"][0]
    by_model = {shown[side]["model_id"]: shown[side] for side in "ab"}
    assert by_model[MODELS[0]]["bo"] and by_model[MODELS[0]]["en"] is None
    assert by_model[MODELS[1]]["en"] and by_model[MODELS[1]]["bo"] is None
    assert evidence(client, user_headers, evaluation)["items"][0]["translation"] == "missing"
    assert translate(client, user_headers, evaluation).json() == {"translating": 1}


def test_battles_wait_for_the_first_translations_but_not_for_lost_ones(client, user_headers, provider, db, clock):
    evaluation = study(client, user_headers, TIBETAN, input_language="bo")
    db.query(ArenaQuestion).update({"text_en": None, "translation_started_at": clock()})
    db.commit()
    refused = start(client, user_headers, evaluation)
    assert refused.status_code == 409 and "still being translated" in refused.json()["detail"]
    assert translate(client, user_headers, evaluation).json() == {"translating": 0}
    db.query(ArenaQuestion).update({"translation_started_at": clock() - datetime.timedelta(minutes=16)})
    db.commit()
    assert start(client, user_headers, evaluation).status_code == 202


def personal(client, headers, evaluation, budget=10):
    root = "/platform/funding"
    assert client.post(root + "/key/save", headers=headers, json={"key": "personal-sample-key"}).is_success
    assert client.put(f"{root}/evaluation/{evaluation['id']}", headers=headers, json={"source": "personal", "budget": budget}).is_success


def test_a_funded_challenge_pays_for_its_translations(client, funded, user_headers, provider, battle_worker, db):
    evaluation = publish(client, user_headers, draft(client, user_headers, input_language="bo"))
    personal(client, user_headers, evaluation)
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": TIBETAN}))
    job = db.query(PredictionJob).one()
    assert job.state == "completed" and 0 < job.spent == job.amount < job.budget_usd
    assert provider.calls[-1].settings.max_prompt_price == Decimal("0.000005")

    assert start(client, user_headers, evaluation).status_code == 202
    reserved = db.query(Charge).one().reserved
    battle_worker.drain()

    db.expire_all()
    charge = db.query(Charge).one()
    back = [call for call in provider.calls if call.system == ANSWER_PROMPT]
    assert len(back) == 2 and all(call.settings.max_completion_price == Decimal("0.00002") for call in back)
    from models import Battle
    battle = db.query(Battle).one()
    assert battle.output_a_translated and charge.state == "settled"
    assert battle.cost_usd_a + battle.cost_usd_b < charge.amount < reserved
    # The ledger row is not one of the owner's prediction jobs.
    assert client.get(f"/platform/evaluations/{evaluation['id']}/predictions", headers=user_headers).json() == []


def test_an_unconfirmed_translation_bill_holds_the_reservation(client, funded, user_headers, provider, battle_worker, db):
    evaluation = publish(client, user_headers, draft(client, user_headers, input_language="bo"))
    personal(client, user_headers, evaluation)
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": TIBETAN}))
    assert start(client, user_headers, evaluation).status_code == 202
    provider.script(TRANSLATOR, fail="connection lost")
    battle_worker.drain()
    charge = db.query(Charge).one()
    assert charge.state == "uncertain" and charge.amount == charge.reserved
    battle = client.get("/arena/battles/open", headers=user_headers).json()
    assert battle["status"] == "ready" and battle["output_translation"] == "failed"  # still votable


def test_an_unsponsored_translator_leaves_the_question_and_says_why(client, funded, user_headers, provider, db):
    accept(client, user_headers, contribute(client, user_headers, funded, {"id": "q1", "input": ENGLISH}))
    assert not provider.calls and not db.query(PredictionJob).count()
    assert "not sponsored" in evidence(client, user_headers, funded, case_id="q1")["translation_error"]
    assert start(client, user_headers, funded).status_code == 202  # voting goes on as before


def test_a_budget_too_small_for_the_questions_spends_nothing(client, funded, user_headers, provider, db):
    evaluation = publish(client, user_headers, draft(client, user_headers, input_language="bo"))
    personal(client, user_headers, evaluation, budget=0.01)
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": TIBETAN}))
    assert not provider.calls
    assert "budget" in evidence(client, user_headers, evaluation, case_id="q1")["translation_error"]


def test_many_questions_are_translated_in_batches(client, user_headers, provider, db):
    study(client, user_headers, *[f"{TIBETAN} {i}" for i in range(20)], input_language="bo")
    assert db.query(ArenaQuestion).filter(ArenaQuestion.text_en.isnot(None)).count() == 20
    assert db.query(ArenaQuestion).filter(ArenaQuestion.translation_started_at.isnot(None)).count() == 0


def test_a_lost_answer_translation_settles_the_funds(client, funded, user_headers, provider, battle_worker, db, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, input_language="bo"))
    personal(client, user_headers, evaluation)
    accept(client, user_headers, contribute(client, user_headers, evaluation, {"id": "q1", "input": TIBETAN}))
    assert start(client, user_headers, evaluation).status_code == 202
    from models import Battle
    from models.battle import BattleStatus
    from service import funding
    battle = db.query(Battle).one()
    assert funding.claim(db, battle)
    battle.output_a = battle.output_b = "An answer."
    battle.cost_usd_a = battle.cost_usd_b = Decimal("0.001")
    battle.status = BattleStatus.READY
    battle.created_at = clock() - datetime.timedelta(minutes=11)
    db.commit()
    battle_worker.sweep_stuck_battles()
    db.expire_all()
    assert db.query(Charge).one().state == "uncertain"


def test_translating_an_imported_study_does_not_break_its_next_import(client, user_headers, provider, db):
    from scripts.transfer_platform_study import export_study, import_study
    from test_platform_transfer import resign
    provider.script(TRANSLATOR, fail="overloaded")
    evaluation = study(client, user_headers, TIBETAN, input_language="bo")
    owner = user_headers["Authorization"].removeprefix("Bearer ")
    bundle = export_study(db, owner, [evaluation["id"]])
    for row in bundle["tables"]["arena_question"]:
        del row["text_bo"], row["translation_started_at"]  # as an older version exported it
    resign(bundle)
    db.rollback()
    provider.script(TRANSLATOR, output=ENGLISH)
    assert translate(client, user_headers, evaluation).json() == {"translating": 1}
    assert import_study(db, owner, bundle)["rows_created"] == 0
    db.expire_all()
    assert db.query(ArenaQuestion).one().text_en == ENGLISH


def test_migration_adds_and_removes_the_columns(app):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect
    import database
    config = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    names = {"text_bo", "translation_started_at"}
    def columns():
        return {column["name"] for column in inspect(database.engine).get_columns("arena_question")}
    command.stamp(config, "a7c3e9d1f5b8")
    try:
        command.downgrade(config, "c2d7e9f4a1b6")
        assert not names & columns()
    finally:
        command.upgrade(config, "a7c3e9d1f5b8")
    assert names <= columns()
