"""People correct the drafts, a second person checks, and the texts go into the paper."""
import io
import zipfile

import pytest
from PIL import Image

from models import Category, User
from models.platform import Draft, PaperText
from ports.object_storage import S3ObjectStorage
from service import corrections
from test_drafts import ais, look, recordings, start, table, usage, wav, worker, zipped, IDS  # noqa: F401
from test_papers import ROOT, paper

TASHI, WRONG = "བཀྲ་ཤིས་བདེ་ལེགས།", "བཀྲ་ཤིས་བདེ་ལེག།"


def get(client, headers, source, path="", expect=200, **params):
    response = client.get(f"{ROOT}/{source['id']}/texts{path}", headers=headers, params=params)
    assert response.status_code == expect, response.text
    return response.json()


def item(client, headers, source, name, expect=200):
    return get(client, headers, source, "/item", expect, file=name)


def save(client, headers, source, name, text="", status="done", revision=0, draft=None, expect=200):
    response = client.put(f"{ROOT}/{source['id']}/texts", headers=headers,
                          json={"file": name, "text": text, "status": status, "revision": revision, "draft": draft})
    assert response.status_code == expect, response.text
    return response.json()


def check(client, headers, source, name, text="", status="done", revision=1, expect=200):
    response = client.post(f"{ROOT}/{source['id']}/texts/check", headers=headers,
                           json={"file": name, "text": text, "status": status, "revision": revision})
    assert response.status_code == expect, response.text
    return response.json()


def publish(client, headers, source, expect=200):
    response = client.post(f"{ROOT}/{source['id']}/texts/publish", headers=headers)
    assert response.status_code == expect, response.text
    return response.json()


def send(client, headers, source, name, rows):
    response = client.post(f"{ROOT}/{source['id']}/drafts/file", headers=headers, data={"name": name},
                           files={"drafts_file": ("d.csv", table([["file", "text"], *rows]))})
    assert response.status_code == 200, response.text


@pytest.fixture
def second(make_user, headers_for):
    person = make_user()
    return person, headers_for(person)


def invite(client, headers, source, person, expect=200):
    response = client.post(f"{ROOT}/{source['id']}/checkers", headers=headers, json={"user_id": person.id})
    assert response.status_code == expect, response.text
    return response.json()


def states(answer):
    return {entry["file"]: entry["status"] for entry in answer["files"]}


def test_drafts_become_correct_texts_only_through_a_person(client, admin_headers, worker, db):  # noqa: F811
    clips = recordings(client, admin_headers)
    start(client, admin_headers, clips)
    worker.drain()
    first = item(client, admin_headers, clips, "clip-1.wav")
    assert (first["status"], first["revision"], len(first["drafts"])) == ("open", 0, 3)
    assert first["text"] == next(d["text"] for d in first["drafts"] if d["label"] == first["draft"])
    assert not any(name in str(first) for name in IDS)

    # Left halfway and continued later.
    kept = save(client, admin_headers, clips, "clip-1.wav", "བཀྲ་", "started", draft=first["draft"])
    again = item(client, admin_headers, clips, "clip-1.wav")
    assert (again["text"], again["status"], again["draft"]) == ("བཀྲ་", "started", first["draft"])
    publish(client, admin_headers, clips, expect=409)
    save(client, admin_headers, clips, "clip-1.wav", f" {TASHI}\n", revision=kept["revision"], draft=first["draft"])
    save(client, admin_headers, clips, "clip-2.wav", TASHI)
    save(client, admin_headers, clips, "clip-3.wav", status="unclear")
    overview = get(client, admin_headers, clips)
    assert overview["to_publish"] == 3 and states(overview) == {"clip-1.wav": "done", "clip-2.wav": "done", "clip-3.wav": "unclear"}
    # Nothing is in the paper before the owner says so.
    assert client.get(f"{ROOT}/{clips['id']}", headers=admin_headers).json()["answered_count"] == 0

    done = publish(client, admin_headers, clips)
    assert (done["version"], done["has_key"], done["answered_count"], done["practice_count"], done["unclear_count"]) == (2, True, 1, 1, 1)
    assert [q["answer"] for q in done["questions"]] == [TASHI, TASHI, None]
    publish(client, admin_headers, clips, expect=409)
    db.expire_all()
    rows = {row.media: row for row in db.query(PaperText)}
    assert rows["clip-1.wav"].writer in IDS and rows["clip-1.wav"].draft.startswith("text by")
    assert rows["clip-2.wav"].writer is None and {row.paper_version for row in rows.values()} == {2}
    assert all(row.corrected_by for row in rows.values())


def test_a_file_that_cannot_be_understood_never_goes_into_a_test(client, admin_headers, storage, db):
    from test_papers import start as make_test

    clips = recordings(client, admin_headers, practice=0)
    for name in ("clip-1.wav", "clip-2.wav"):
        save(client, admin_headers, clips, name, TASHI)
    save(client, admin_headers, clips, "clip-3.wav", status="unclear")
    publish(client, admin_headers, clips)
    before = set(storage.objects)
    test = make_test(client, admin_headers, clips, methods=["script"], model_ids=[], judge_model_ids=[], rubric="")
    archive = next(value for key, value in storage.objects.items() if key not in before and key.endswith(".zip"))
    assert test["id"] and sorted(zipfile.ZipFile(io.BytesIO(archive)).namelist()) == ["clip-1.wav", "clip-2.wav"]


def test_a_new_site_files_each_test_under_its_own_kind_of_work(client, admin_headers, storage, db):
    """No category exists at first, and no page can add one."""
    from test_papers import start as make_test

    key = [["file", "answer"], ["1.png", TASHI]]
    pages = paper(client, admin_headers, table(key), "p.csv", zipped({"1.png": b"image"}), kind="pages",
                  input_language="bo", output_language="bo")
    clips = paper(client, admin_headers, table([key[0], ["1.wav", TASHI]]), "c.csv", zipped({"1.wav": wav(5)}), kind="recordings",
                  input_language="bo", output_language="bo")
    program = dict(methods=["script"], model_ids=[], judge_model_ids=[], rubric="")
    assert db.query(Category).count() == 0
    for source in (pages, clips, pages):
        make_test(client, admin_headers, source, **program)
    db.expire_all()
    # The first test's category is neither taken for other work nor made twice.
    assert sorted((row.name, len(row.challenges)) for row in db.query(Category)) == [("OCR", 2), ("STT", 1)]


def test_the_ais_take_turns_with_the_first_draft(client, admin_headers, worker, db):  # noqa: F811
    clips = recordings(client, admin_headers, lengths=(5,) * 6)
    start(client, admin_headers, clips)
    worker.drain()
    begun = [item(client, admin_headers, clips, f"clip-{n}.wav")["text"] for n in range(1, 7)]
    assert len(set(begun[:3])) == 3 and begun[:3] == begun[3:]


def test_an_older_page_never_overwrites_a_newer_text(client, admin_headers):
    clips = recordings(client, admin_headers)
    save(client, admin_headers, clips, "clip-1.wav", "ཀ", "started")
    save(client, admin_headers, clips, "clip-1.wav", "ཁ", "started", expect=409)
    assert item(client, admin_headers, clips, "clip-1.wav")["text"] == "ཀ"
    save(client, admin_headers, clips, "clip-1.wav", "  ", revision=1, expect=422)
    save(client, admin_headers, clips, "none.wav", "ཀ", expect=404)
    save(client, admin_headers, clips, "clip-2.wav", "ཀ", draft="A", expect=409)


def test_a_second_person_checks_and_the_owner_settles(client, admin_headers, second, worker, db):  # noqa: F811
    person, theirs = second
    clips = recordings(client, admin_headers)
    start(client, admin_headers, clips)
    worker.drain()
    get(client, theirs, clips, expect=404)
    assert [c["username"] for c in invite(client, admin_headers, clips, person)["checkers"]] == [person.username]
    invite(client, admin_headers, clips, person, expect=409)
    assert get(client, theirs, clips)["files"] == []
    item(client, theirs, clips, "clip-1.wav", expect=404)

    for name in ("clip-1.wav", "clip-2.wav"):
        save(client, admin_headers, clips, name, TASHI, draft="A")
    seen = item(client, theirs, clips, "clip-1.wav")
    assert (seen["text"], seen["drafts"], seen["draft"]) == (TASHI, [], None)
    # Nothing else of the private paper, and no writing.
    for path in ("", "/drafts"):
        assert client.get(f"{ROOT}/{clips['id']}{path}", headers=theirs).status_code in (403, 404)
    save(client, theirs, clips, "clip-1.wav", "ཀ", revision=1, expect=403)
    publish(client, theirs, clips, expect=403)
    get(client, theirs, clips, "/results", expect=403)

    check(client, theirs, clips, "clip-1.wav", f"{TASHI}\n")
    check(client, theirs, clips, "clip-2.wav", WRONG)
    overview = get(client, admin_headers, clips)
    assert {f["file"]: f["check"] for f in overview["files"]} == {"clip-1.wav": "agreed", "clip-2.wav": "differs", "clip-3.wav": None}
    # The one they differ on waits.
    assert overview["to_publish"] == 1
    assert publish(client, admin_headers, clips)["questions"][1]["answer"] is None

    differs = item(client, admin_headers, clips, "clip-2.wav")
    assert differs["check"] == {"status": "differs", "text": WRONG, "by": person.username}
    # A page opened before the check cannot settle it unseen.
    save(client, admin_headers, clips, "clip-2.wav", TASHI, revision=1, expect=409)
    assert save(client, admin_headers, clips, "clip-2.wav", TASHI, revision=differs["revision"])["check"] == "settled"
    check(client, theirs, clips, "clip-2.wav", WRONG, revision=3, expect=409)
    assert publish(client, admin_headers, clips)["questions"][1]["answer"] == TASHI

    response = client.delete(f"{ROOT}/{clips['id']}/checkers/{person.id}", headers=admin_headers)
    assert response.json()["checkers"] == []
    get(client, theirs, clips, expect=404)


def test_nobody_checks_an_own_text(client, admin_headers, db):
    clips = recordings(client, admin_headers)
    owner = db.query(User).filter_by(role="admin").one()
    invite(client, admin_headers, clips, owner, expect=422)
    save(client, admin_headers, clips, "clip-1.wav", TASHI)
    check(client, admin_headers, clips, "clip-1.wav", TASHI, expect=404)


def test_files_reach_only_the_owner_and_the_checker_of_a_finished_text(client, admin_headers, second):
    person, theirs = second
    clips = recordings(client, admin_headers)
    invite(client, admin_headers, clips, person)

    def media(headers, name="clip-1.wav"):
        return client.get(f"{ROOT}/{clips['id']}/texts/media", headers=headers, params={"file": name})
    answer = media(admin_headers)
    assert (answer.content, answer.headers["content-type"]) == (wav(5), "audio/wav")
    assert media(admin_headers, "../x").status_code == 404
    assert media(theirs).status_code == 404 and media({}).status_code in (401, 403)
    save(client, admin_headers, clips, "clip-1.wav", TASHI)
    assert media(theirs).status_code == 200 and media(theirs, "clip-2.wav").status_code == 404


def test_a_tiff_page_is_shown_as_jpeg(client, admin_headers):
    out = io.BytesIO()
    Image.new("RGB", (4, 4)).save(out, "TIFF")
    pages = paper(client, admin_headers, table([["file"], ["p.tif"]]), "p.csv", zipped({"p.tif": out.getvalue()}),
                  kind="pages", input_language="bo", output_language="bo")
    answer = client.get(f"{ROOT}/{pages['id']}/texts/media", headers=admin_headers, params={"file": "p.tif"})
    assert answer.headers["content-type"] == "image/jpeg" and answer.content[:2] == b"\xff\xd8"


def test_the_ranking_waits_for_practice_and_compares_the_same_files(client, admin_headers, db):
    names = [f"clip-{n}.wav" for n in range(1, 8)]
    clips = recordings(client, admin_headers, lengths=(5,) * 7, practice=6)
    send(client, admin_headers, clips, "Good", [[n, TASHI] for n in names])
    send(client, admin_headers, clips, "Weak", [[n, WRONG] for n in names])
    send(client, admin_headers, clips, "Same", [[n, TASHI] for n in names[:6]])
    send(client, admin_headers, clips, "Little", [[names[0], TASHI]])
    for name in names[:5]:
        save(client, admin_headers, clips, name, TASHI)
    assert get(client, admin_headers, clips, "/results") == {"left": 1, "files": 0, "ais": [], "not_compared": []}
    save(client, admin_headers, clips, names[5], TASHI)
    found = get(client, admin_headers, clips, "/results")
    assert (found["left"], found["files"], found["not_compared"]) == (0, 6, ["Little"])
    assert [(ai["name"], ai["equal_to_first"]) for ai in found["ais"]] == [("Good", False), ("Same", True), ("Weak", False)]
    assert found["ais"][0]["errors"] == 0 and found["ais"][2]["errors"] > 0
    assert found["ais"][2]["mistakes"] == [{"wrote": "ལེག", "correct": "ལེགས", "count": 6}]


def test_the_ranking_names_the_ais_and_few_files_prove_nothing(client, admin_headers, worker):  # noqa: F811
    clips = recordings(client, admin_headers)
    start(client, admin_headers, clips)
    worker.drain()
    save(client, admin_headers, clips, "clip-1.wav", "text by 1")
    found = get(client, admin_headers, clips, "/results")
    assert found["ais"][0]["name"] == "Two" and all(ai["equal_to_first"] for ai in found["ais"][1:])


def test_a_table_with_other_texts_replaces_finished_ones_and_new_files_clear_all(client, admin_headers, db):
    clips = recordings(client, admin_headers)
    save(client, admin_headers, clips, "clip-1.wav", TASHI)
    save(client, admin_headers, clips, "clip-2.wav", "ཀ", "started")
    answers = client.post(f"{ROOT}/{clips['id']}/answers", headers=admin_headers, files={
        "answers_file": ("a.csv", table([["file", "answer"], ["clip-1.wav", "ཁ"], ["clip-2.wav", "ཁ"]]))})
    assert answers.status_code == 200, answers.text
    assert item(client, admin_headers, clips, "clip-1.wav")["text"] == "ཁ"
    assert item(client, admin_headers, clips, "clip-2.wav")["text"] == "ཀ"
    replaced = client.post(f"{ROOT}/{clips['id']}/questions", headers=admin_headers, files={
        "questions_file": ("q.csv", table([["file"], ["new.wav"]])), "media_file": ("m.zip", zipped({"new.wav": wav(5)}))})
    assert replaced.status_code == 200, replaced.text
    assert db.query(PaperText).count() == 0 == db.query(Draft).count()


def test_the_writing_rules_are_for_the_owner_and_the_checkers(client, admin_headers, second, user_headers):
    person, theirs = second
    clips = recordings(client, admin_headers)
    invite(client, admin_headers, clips, person)
    changed = client.patch(f"{ROOT}/{clips['id']}", headers=admin_headers, json={
        "writing_rules": "Numbers as words", "access": "public", "maker": "M", "license": "CC0", "rights_confirmed": True})
    assert changed.json()["writing_rules"] == "Numbers as words"
    assert get(client, theirs, clips)["rules"] == "Numbers as words"
    assert "writing_rules" not in client.get(f"{ROOT}/{clips['id']}", headers=user_headers).json()
    get(client, user_headers, clips, expect=404)


@pytest.mark.parametrize("gaps, chance", [([0.1] * 4, True), ([0.1] * 6, False), ([0.1, -0.1] * 5, True)])
def test_what_can_be_chance(gaps, chance):
    assert corrections._can_be_chance([0] * len(gaps), gaps) is chance


def test_one_file_of_a_large_zip_is_read_in_parts():
    content = zipped({"big.bin": bytes(3_000_000), "clip.wav": wav(5)})
    asked = []

    class Client:
        class exceptions:
            ClientError = RuntimeError

        def head_object(self, **_):
            return {"ContentLength": len(content)}

        def get_object(self, Range, **_):
            first, last = map(int, Range.removeprefix("bytes=").split("-"))
            asked.append(last - first + 1)
            return {"Body": io.BytesIO(content[first:last + 1])}
    with zipfile.ZipFile(io.BytesIO(content)) as whole, S3ObjectStorage("b", Client()).open("k") as stored, zipfile.ZipFile(stored) as source:
        assert source.read("clip.wav") == whole.read("clip.wav")
    assert max(asked) <= 512 * 1024 and sum(asked) < len(content)
