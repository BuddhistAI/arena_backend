"""AIs write drafts of the texts of recordings and page images."""
import csv
import io
import uuid
import wave
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet

from models.platform import Draft, DraftRun
from ports.model_gateway import OPENROUTER, GatewayModel, SpeechModel, Usage
from service import drafts, funding
from test_papers import ROOT, jsonl, paper

SPEECH = [SpeechModel("openai/whisper-large-v3", "Whisper Large V3", second_price=Decimal("0.0001")),
          SpeechModel("a/two", "Two", second_price=Decimal("0.0002")),
          SpeechModel("a/three", "Three", prompt_price=Decimal("0.000001"), completion_price=Decimal("0.000002"))]
IDS = [model.id for model in SPEECH]


def wav(seconds):
    out = io.BytesIO()
    with wave.open(out, "wb") as sound:
        sound.setnchannels(1), sound.setsampwidth(1), sound.setframerate(1000)
        sound.writeframes(b"\x80" * int(seconds * 1000))
    return out.getvalue()


def table(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode()


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return out.getvalue()


def recordings(client, headers, lengths=(5, 20, 30), practice=1, expect=201):
    names = [f"clip-{number}.wav" for number in range(1, len(lengths) + 1)]
    rows = [["file", "set"], *([name, "practice" if place < practice else ""] for place, name in enumerate(names))]
    return paper(client, headers, table(rows), "clips.csv", zipped({n: wav(s) for n, s in zip(names, lengths)}), expect=expect,
                 kind="recordings", input_language="bo", output_language="bo")


@pytest.fixture
def ais(model_gateway):
    model_gateway.speech_models = list(SPEECH)
    for identifier in IDS:
        model_gateway.script(identifier, output=f"text by {IDS.index(identifier)}", usage=usage("0.0005"))
    return model_gateway


@pytest.fixture
def worker(app, ais, storage, clock):
    import database

    return drafts.DraftWorker(database.SessionLocal, lambda: ais, lambda: storage, clock)


def usage(cost, reason="stop"):
    return Usage(prompt_tokens=1, completion_tokens=1, cost_usd=Decimal(cost), served_model="m", provider="p", finish_reason=reason)


def start(client, headers, source, expect=202, **changes):
    body = {"request_id": str(uuid.uuid4()), "model_ids": IDS, "files": "all", "max_usd": 5, **changes}
    response = client.post(f"{ROOT}/{source['id']}/drafts", headers=headers, json=body)
    assert response.status_code == expect, response.text
    return response.json()


def look(client, headers, source):
    response = client.get(f"{ROOT}/{source['id']}/drafts", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_cost_is_there_before_the_start_and_three_ais_write_every_clip(client, admin_headers, worker, ais, db):
    clips = recordings(client, admin_headers)
    options = client.get(f"{ROOT}/{clips['id']}/drafts/options", headers=admin_headers).json()
    assert options["payer"] == "platform" and options["files"] == {"practice": 1, "all": 3}
    first = options["models"][0]
    # 5 seconds are counted as 10, the least that some providers bill.
    assert (first["id"], first["first"]) == (IDS[0], True) and first["most_usd"] == {"practice": 0.001, "all": 0.006}
    most = sum(model["most_usd"]["all"] for model in options["models"])

    begun = start(client, admin_headers, clips, max_usd=most)
    assert (begun["run"]["status"], begun["total"], begun["ready"]) == ("queued", 9, 0)
    assert begun["run"]["budget_usd"] == pytest.approx(most)
    start(client, admin_headers, clips, expect=409)
    worker.drain()

    seen = look(client, admin_headers, clips)
    assert (seen["run"]["status"], seen["ready"], seen["failed"], seen["again"]) == ("completed", 9, 0, 0)
    assert seen["run"]["spent_usd"] == pytest.approx(0.0045) and seen["run"]["cost_complete"]
    assert [item["file"] for item in seen["files"]] == ["clip-1.wav", "clip-2.wav", "clip-3.wav"]
    assert all([d["label"] for d in item["drafts"]] == ["A", "B", "C"] for item in seen["files"])
    assert {call["language"] for call in ais.media_calls} == {"bo"} and {call["format"] for call in ais.media_calls} == {"wav"}
    assert sorted(call["data"] for call in ais.media_calls)[0] == sorted([wav(5), wav(20), wav(30)])[0]
    # A draft is not a correct text.
    assert client.get(f"{ROOT}/{clips['id']}", headers=admin_headers).json()["answered_count"] == 0
    # What is there is not written, or paid, twice.
    start(client, admin_headers, clips, expect=409)
    assert len(ais.media_calls) == 9


def test_the_names_of_the_ais_stay_hidden(client, admin_headers, worker):
    clips = recordings(client, admin_headers)
    start(client, admin_headers, clips)
    worker.drain()
    text = client.get(f"{ROOT}/{clips['id']}/drafts", headers=admin_headers).text
    assert not any(name in text for name in [*IDS, *(model.name for model in SPEECH)])


def test_one_failed_draft_does_not_stop_the_others_and_only_it_is_tried_again(client, admin_headers, worker, ais):
    clips = recordings(client, admin_headers)
    ais.script(IDS[1], fail="provider down with a secret")
    start(client, admin_headers, clips)
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert (seen["run"]["status"], seen["ready"], seen["failed"], seen["again"]) == ("completed", 6, 3, 3)
    assert not seen["run"]["cost_complete"] and "secret" not in str(seen)
    assert {d["problem"] for item in seen["files"] for d in item["drafts"]} == {None, "failed"}

    ais.script(IDS[1], output="now it works", usage=usage("0.0005"))
    calls = len(ais.media_calls)
    start(client, admin_headers, clips, model_ids=[], again=True, max_usd=seen["again_usd"])
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert (seen["ready"], seen["failed"]) == (9, 0) and len(ais.media_calls) == calls + 3


def test_an_unexpected_error_of_one_call_does_not_stop_the_others(client, admin_headers, worker, ais):
    clips = recordings(client, admin_headers)
    transcribe = ais.transcribe

    def broken_once(*args, **options):
        if len(ais.media_calls) == 0:
            transcribe(*args, **options)
            raise KeyError("a bug")
        return transcribe(*args, **options)

    ais.transcribe = broken_once
    start(client, admin_headers, clips, model_ids=IDS[:1])
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert seen["run"]["status"] == "completed" and seen["ready"] + seen["failed"] == 3 and seen["ready"] >= 1


def test_an_empty_or_cut_answer_is_no_draft_but_is_paid(client, admin_headers, worker, ais):
    clips = recordings(client, admin_headers, lengths=(5,), practice=0)
    ais.script(IDS[0], output="   ", usage=usage("0.0003"))
    ais.script(IDS[1], output="half of the te", usage=usage("0.0003", "length"))
    start(client, admin_headers, clips, model_ids=IDS[:2])
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert {d["problem"] for d in seen["files"][0]["drafts"]} == {"no_answer", "cut"}
    assert seen["run"]["spent_usd"] == pytest.approx(0.0006) and seen["run"]["cost_complete"]


def test_no_call_starts_when_it_could_go_over_the_limit(client, admin_headers, worker, ais):
    clips = recordings(client, admin_headers)
    ais.script(IDS[0], output="dear", usage=usage("4"))
    start(client, admin_headers, clips, model_ids=IDS[:1])
    worker.drain()
    seen = look(client, admin_headers, clips)
    # The calls that were on their way together end; nothing follows.
    assert seen["run"]["status"] in ("budget_exhausted", "completed") and seen["ready"] <= 3
    start(client, admin_headers, clips, max_usd=0.000001, model_ids=IDS[1:2], expect=409)


def test_over_the_limit_the_rest_is_not_written(client, admin_headers, worker, ais, monkeypatch):
    monkeypatch.setattr(drafts, "CONCURRENCY", 1)
    clips = recordings(client, admin_headers)
    ais.script(IDS[0], output="dear", usage=usage("4"))
    start(client, admin_headers, clips, model_ids=IDS[:1])
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert (seen["run"]["status"], seen["ready"], seen["again"]) == ("budget_exhausted", 1, 2)


def test_stop_keeps_what_is_there(client, admin_headers, worker, ais, monkeypatch, clock):
    monkeypatch.setattr(drafts, "CONCURRENCY", 1)
    clips = recordings(client, admin_headers)
    path = f"{ROOT}/{clips['id']}/drafts/stop"
    start(client, admin_headers, clips)
    assert client.post(path, headers=admin_headers).json()["run"]["status"] == "cancelled"
    clock.advance(timedelta(minutes=1))
    worker.drain()
    assert ais.media_calls == []

    transcribe = ais.transcribe

    def stop_during_the_second(*args, **options):
        if len(ais.media_calls) == 1:
            assert client.post(path, headers=admin_headers).json()["run"]["stopping"]
        return transcribe(*args, **options)

    ais.transcribe = stop_during_the_second
    start(client, admin_headers, clips)
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert (seen["run"]["status"], seen["ready"], seen["again"]) == ("cancelled", 2, 7)


def test_long_recordings_are_refused_by_name(client, admin_headers):
    detail = recordings(client, admin_headers, lengths=(5, 75), expect=422)["detail"]
    assert "clip-2.wav" in detail and "75 seconds" in detail and "clip-1.wav" not in detail
    recordings(client, admin_headers, lengths=(60.5,))  # an encoder adds a little


def test_a_file_that_cannot_be_used_costs_nothing(client, admin_headers, worker, ais, db):
    rows = table([["file"], ["old.wav"], ["notes.xyz"]])
    clips = paper(client, admin_headers, rows, "t.csv", zipped({"old.wav": wav(5), "notes.xyz": b"?"}), kind="recordings",
                  input_language="bo", output_language="bo")
    start(client, admin_headers, clips, model_ids=IDS[:1])
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert [d["problem"] for item in seen["files"] for d in item["drafts"]] == [None, "format"]
    assert seen["again"] == 0 and len(ais.media_calls) == 1


def test_without_an_own_key_nobody_but_an_administrator_starts(client, user_headers, worker, ais, monkeypatch, db):
    clips = recordings(client, user_headers)
    path = f"{ROOT}/{clips['id']}/drafts/options"
    assert client.get(path, headers=user_headers).json()["payer"] is None
    start(client, user_headers, clips, expect=402)

    monkeypatch.setenv("STUDIO_KEY_ENCRYPTION", Fernet.generate_key().decode())
    monkeypatch.setattr("routers.funding.check_key", lambda key: {"valid": True})
    used = []
    monkeypatch.setattr(funding, "gateway", lambda key: used.append(funding.decrypt(key)) or ais)
    assert client.post("/platform/funding/key/save", headers=user_headers, json={"key": "personal-sample-key"}).is_success
    assert client.get(path, headers=user_headers).json()["payer"] == "personal"
    start(client, user_headers, clips)
    worker.gateway = lambda: pytest.fail("the site's key was used")
    worker.drain()
    assert used == ["personal-sample-key"] and look(client, user_headers, clips)["ready"] == 9


def test_the_sites_money_has_one_limit_for_runs_and_drafts(client, admin_headers, ais, monkeypatch):
    clips = recordings(client, admin_headers)
    monkeypatch.setenv("PLATFORM_AI_DAILY_BUDGET_USD", "0.02")
    start(client, admin_headers, clips, model_ids=IDS[1:2])
    start(client, admin_headers, recordings(client, admin_headers), model_ids=IDS[1:2], expect=429)
    monkeypatch.setenv("PLATFORM_AI_DAILY_BUDGET_USD", "10")
    monkeypatch.setenv("PLATFORM_AI_MAX_RUN_BUDGET_USD", "0.001")
    start(client, admin_headers, recordings(client, admin_headers), expect=422)


def test_only_the_owner_sees_and_starts_drafts(client, user_headers, make_user, headers_for, ais):
    clips = recordings(client, user_headers)
    other = headers_for(make_user())
    start(client, other, clips, expect=404)
    client.patch(f"{ROOT}/{clips['id']}", headers=user_headers,
                 json=dict(access="public", maker="M", license="CC0", rights_confirmed=True))
    start(client, other, clips, expect=403)
    assert client.get(f"{ROOT}/{clips['id']}/drafts", headers=other).status_code == 403
    texts = paper(client, user_headers, kind="letters", content=jsonl({"question": "A or B?", "answer": "A"}))
    assert client.get(f"{ROOT}/{texts['id']}/drafts", headers=user_headers).status_code == 422


def test_texts_of_other_ais_come_as_a_file(client, user_headers):
    clips = recordings(client, user_headers)
    path = f"{ROOT}/{clips['id']}/drafts/file"

    def send(rows, name="Our own AI", expect=200):
        response = client.post(path, headers=user_headers, data={"name": name}, files={"drafts_file": ("d.csv", table(rows))})
        assert response.status_code == expect, response.text
        return response.json()

    seen = send([["file", "text"], ["clip-1.wav", "one"], ["clip-2.wav", ""]])
    assert seen["ready"] == seen["total"] == 1 and seen["files"][0]["drafts"][0]["text"] == "one" and "Our own AI" not in str(seen)
    assert send([["file", "text"], ["clip-1.wav", "better"]])["files"][0]["drafts"][0]["text"] == "better"
    assert "clip-9.wav" in send([["file", "text"], ["clip-9.wav", "x"]], expect=422)["detail"]
    send([["file", "text"], ["clip-1.wav", ""]], expect=422)


def test_page_images_go_to_ais_that_read_images_and_tiff_is_converted(client, admin_headers, worker, ais):
    from PIL import Image

    def model(identifier, takes=("text", "image"), provider=OPENROUTER):
        return GatewayModel(provider=provider, id=identifier, name=identifier, input_modalities=takes, output_modalities=("text",),
                            prompt_price=Decimal("0.000001"), completion_price=Decimal("0.000002"), released_at=datetime(2026, 1, 1))

    ais.models = [model("google/sees"), model("google/reads", ("text",)), model("own/sees", provider="Monlam"), model("google/sees:batch")]
    ais.script("google/sees", output="ཀ་ཁ།", usage=usage("0.001"))
    image = {}
    for form in ("PNG", "TIFF"):
        out = io.BytesIO()
        Image.new("RGB", (4, 4)).save(out, form)
        image[form] = out.getvalue()
    pages = paper(client, admin_headers, table([["file"], ["1.png"], ["2.tif"]]), "p.csv",
                  zipped({"1.png": image["PNG"], "2.tif": image["TIFF"]}), kind="pages", input_language="bo", output_language="bo")
    options = client.get(f"{ROOT}/{pages['id']}/drafts/options", headers=admin_headers).json()
    assert [item["id"] for item in options["models"]] == ["google/sees"]
    start(client, admin_headers, pages, model_ids=["google/sees"])
    worker.drain()
    assert look(client, admin_headers, pages)["ready"] == 2
    assert [call["format"] for call in sorted(ais.media_calls, key=lambda c: c["format"])] == ["image/jpeg", "image/png"]
    assert "Tibetan" in ais.media_calls[0]["prompt"]


def test_a_run_whose_process_died_goes_on(client, admin_headers, worker, ais, db, clock):
    clips = recordings(client, admin_headers)
    start(client, admin_headers, clips, model_ids=IDS[:1])
    run = db.query(DraftRun).one()
    run.status, run.updated_at = "running", clock()
    db.query(Draft).filter_by(media="clip-1.wav").update({"status": "running"})
    db.commit()
    worker.drain()
    assert ais.media_calls == []  # another process may still be at work
    clock.advance(timedelta(minutes=16))
    worker.drain()
    seen = look(client, admin_headers, clips)
    assert (seen["run"]["status"], seen["ready"], seen["failed"]) == ("completed", 2, 1)
    assert not seen["run"]["cost_complete"]


def test_new_files_or_a_deleted_paper_take_the_drafts_away_but_not_the_record_of_the_cost(client, admin_headers, worker, ais, db):
    clips = recordings(client, admin_headers)
    start(client, admin_headers, clips)
    worker.drain()
    response = client.post(f"{ROOT}/{clips['id']}/questions", headers=admin_headers, files={
        "questions_file": ("c.csv", table([["file"], ["new.wav"]])), "media_file": ("m.zip", zipped({"new.wav": wav(3)}))})
    assert response.status_code == 200, response.text
    assert look(client, admin_headers, clips)["files"] == []

    transcribe = ais.transcribe

    def delete_meanwhile(*args, **options):
        assert client.delete(f"{ROOT}/{clips['id']}", headers=admin_headers).status_code == 204
        return transcribe(*args, **options)

    ais.transcribe = delete_meanwhile
    start(client, admin_headers, clips, model_ids=IDS[:1])
    worker.drain()
    db.expire_all()
    assert db.query(Draft).count() == 0
    assert sorted(float(run.spent_usd) for run in db.query(DraftRun)) == [0.0005, 0.0045]


def test_a_test_made_from_the_paper_does_not_get_the_lengths(client, admin_headers, storage, db):
    from models.platform import Paper
    clips = recordings(client, admin_headers, practice=0)
    assert [case["seconds"] for case in db.query(Paper).one().cases] == [5, 20, 30]
    answers = table([["file", "answer"], *([f"clip-{n}.wav", "ཀ་ཁ།"] for n in (1, 2, 3))])
    done = client.post(f"{ROOT}/{clips['id']}/answers", headers=admin_headers, files={"answers_file": ("a.csv", answers)})
    assert done.status_code == 200 and done.json()["has_key"], done.text
    db.expire_all()
    assert db.query(Paper).one().cases[0]["seconds"] == 5
