"""Arena Challenges from an uploaded skill: instead of writing the Arena
Prompt, an admin uploads a skill as a zip. The preview shows the prompt it
makes (SKILL.md, then its reference files) and what happens to each file, and
stores nothing. Creating takes the same zip again and stores it privately as
it is, next to a snapshot of the imported files.

OpenRouter is the in-memory ``model_gateway``, S3 the in-memory ``storage``.
"""

import hashlib
import io
import json
import re
import stat
import zipfile

import pytest

from models.arena_challenge import ArenaChallenge
from service import arena_skills, skill_zip
from test_arena_challenges import (  # noqa: F401  (openrouter is a fixture)
    STARTING_POOL,
    arena_challenge_fields,
    listed,
    openrouter,
)
from test_battle_start import start_battle

SKILL_MD = """---
name: tibetan-translator
description: Translates Tibetan Buddhist texts into English.
license: MIT
---

# Tibetan translator

Translate the text into English. Use the glossary.
"""
SKILL = {
    "SKILL.md": SKILL_MD,
    "reference/glossary.md": "byang chub sems dpa: bodhisattva\n",
    "scripts/segment.py": "print('segments')\n",
    "logo.png": b"\x89PNG",
    ".env": "SECRET=1",
    "LICENSE": "MIT License...",
}
IMPORTED = ("SKILL.md", "reference/glossary.md", "scripts/segment.py")
EXPECTED_PROMPT = (
    "# Tibetan translator\n\nTranslate the text into English. Use the glossary."
    "\n\n---\n\n# reference/glossary.md\n\nbyang chub sems dpa: bodhisattva"
)
PREVIEW = "/arena/challenges/skill-preview"
CREATE = "/arena/challenges/from-skill"


def zipped(files, folder=""):
    """A zip of ``files`` ({path: text or bytes}), all inside ``folder``."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(folder + path, content)
    return buffer.getvalue()


def part(data, name="translator.zip"):
    return {"skill_file": (name, data, "application/zip")}


def preview(client, headers, data=None, name="translator.zip"):
    return client.post(PREVIEW, files=part(zipped(SKILL) if data is None else data, name), headers=headers)


def create_from(client, headers, data=None, name="translator.zip", **overrides):
    fields = arena_challenge_fields(**overrides)
    del fields["prompt"]
    return client.post(
        CREATE,
        data={"fields": json.dumps(fields)},
        files=part(zipped(SKILL) if data is None else data, name),
        headers=headers,
    )


def refusal(response):
    assert response.status_code == 400, response.text
    return response.json()["detail"]


# Preview


def test_preview_makes_the_prompt_from_skill_md_and_its_references(client, admin_headers):
    response = preview(client, admin_headers)

    assert response.status_code == 200, response.text
    skill = response.json()
    assert skill["file_name"] == "translator.zip"
    assert skill["sha256"] == hashlib.sha256(zipped(SKILL)).hexdigest()
    assert skill["name"] == "tibetan-translator"
    assert skill["description"] == "Translates Tibetan Buddhist texts into English."
    assert skill["license"] == "MIT"
    assert skill["prompt"] == EXPECTED_PROMPT
    assert skill["runnable_scripts"] == ["scripts/segment.py"]


def test_preview_says_what_happens_to_each_file(client, admin_headers):
    files = {file["path"]: file for file in preview(client, admin_headers).json()["files"]}

    assert {path: file["role"] for path, file in files.items()} == {
        "SKILL.md": "instructions",
        "reference/glossary.md": "reference",
        "scripts/segment.py": "script",
        "logo.png": "skipped",
        ".env": "skipped",
        "LICENSE": "skipped",
    }
    assert files["logo.png"]["note"] == "files '.png' are not imported"
    assert files[".env"]["note"] == "hidden files are not imported"
    assert files["SKILL.md"]["size"] == len(SKILL_MD.encode())


def test_preview_stores_nothing(client, admin_headers, storage):
    preview(client, admin_headers)

    assert listed(client) == {}
    assert storage.objects == {}


def test_a_zipped_folder_gives_the_same_skill_as_its_files(client, admin_headers):
    files = {f"translator/{path}": content for path, content in SKILL.items()}
    files.update({"__MACOSX/translator/._SKILL.md": b"\x00\x05", ".DS_Store": b"\x00"})

    at_top, in_folder = (preview(client, admin_headers, data).json() for data in (zipped(SKILL), zipped(files)))

    for field in ("prompt", "files", "runnable_scripts", "name"):
        assert in_folder[field] == at_top[field]


@pytest.mark.parametrize(
    "files",
    [
        {"README.md": "No skill here."},
        {"a/b/SKILL.md": "Too deep."},
        {"one/SKILL.md": "One.", "two/SKILL.md": "Two."},
        {"one/SKILL.md": "One.", "README.md": "Next to it."},
    ],
)
def test_a_zip_without_one_clear_skill_md_is_refused(client, admin_headers, files):
    assert "There is no SKILL.md at the top of the zip" in refusal(preview(client, admin_headers, zipped(files)))


def test_skill_md_without_frontmatter_has_no_name_and_is_the_whole_prompt(client, admin_headers):
    skill = preview(client, admin_headers, zipped({"SKILL.md": "Just translate.\n"})).json()

    assert skill["name"] is None and skill["description"] is None
    assert skill["prompt"] == "Just translate."


@pytest.mark.parametrize("data", [b"", b"not a zip", zipped(SKILL)[:-40]])
def test_a_file_that_is_not_a_zip_is_refused(client, admin_headers, data):
    assert "is not a valid zip file" in refusal(preview(client, admin_headers, data))


@pytest.mark.parametrize("path", ["../evil.md", "/etc/evil.md", "a/../../evil.md", "..\\evil.md", "C:\\evil.md"])
def test_a_path_out_of_the_zip_is_refused(client, admin_headers, path):
    assert "paths are not allowed" in refusal(
        preview(client, admin_headers, zipped({"SKILL.md": "Translate.", path: "x"}))
    )


def test_a_symlink_is_refused(client, admin_headers):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SKILL.md", "Translate.")
        link = zipfile.ZipInfo("passwords.md")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "/etc/passwd")

    assert "symlinks are not allowed" in refusal(preview(client, admin_headers, buffer.getvalue()))


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_two_files_at_one_path_are_refused(client, admin_headers):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SKILL.md", "Translate.")
        archive.writestr("SKILL.md", "Something else.")

    assert "appears more than once" in refusal(preview(client, admin_headers, buffer.getvalue()))


def test_corrupt_content_is_refused(client, admin_headers):
    data = bytearray(zipped({"SKILL.md": "Translate the text. " * 50}))
    start = data.index(b"SKILL.md") + len("SKILL.md")
    data[start : start + 8] = b"\xff" * 8

    assert "is corrupt" in refusal(preview(client, admin_headers, bytes(data)))


def test_a_zip_that_is_too_big_is_refused(client, admin_headers, monkeypatch):
    for module in (arena_skills, skill_zip):
        monkeypatch.setattr(module, "MAX_ZIP_BYTES", 100)

    assert "the limit is" in refusal(preview(client, admin_headers))


def test_a_zip_bomb_is_refused(client, admin_headers):
    bomb = zipped({"SKILL.md": "Translate.", "bomb.bin": b"\0" * (skill_zip.MAX_UNCOMPRESSED_BYTES + 1)})
    assert len(bomb) < 100_000

    assert "extracts to" in refusal(preview(client, admin_headers, bomb))


@pytest.mark.parametrize("content", [b"\xff\xfe\x00bad", b"has a \x00 in it"])
def test_a_reference_file_that_is_not_text_is_refused(client, admin_headers, content):
    detail = refusal(preview(client, admin_headers, zipped({"SKILL.md": "Translate.", "notes.txt": content})))

    assert detail.startswith("'notes.txt' is not")


@pytest.mark.parametrize(
    "limit, value, files, expected",
    [
        ("MAX_PROMPT_CHARACTERS", 20, {"SKILL.md": "Translate the text into English."}, "the limit is 20"),
        ("MAX_FILES", 2, {"SKILL.md": "x", "a.md": "a", "b.md": "b"}, "has 3 files to import; the limit is 2"),
        ("MAX_SKILL_BYTES", 5, {"SKILL.md": "Translate."}, "the limit is"),
        ("MAX_PATH_CHARACTERS", 10, {"SKILL.md": "x", "a-long-name.md": "a"}, "at most 10 characters"),
    ],
)
def test_a_skill_over_a_limit_is_refused(client, admin_headers, monkeypatch, limit, value, files, expected):
    monkeypatch.setattr(arena_skills, limit, value)

    assert expected in refusal(preview(client, admin_headers, zipped(files)))


def test_skipped_files_do_not_count_toward_the_limits(client, admin_headers, monkeypatch):
    monkeypatch.setattr(arena_skills, "MAX_FILES", 1)

    assert preview(client, admin_headers, zipped({"SKILL.md": "x", "logo.png": b"1"})).status_code == 200


def test_the_zips_name_is_kept_without_its_folder(client, admin_headers):
    assert preview(client, admin_headers, name="C:\\skills\\my skill.zip").json()["file_name"] == "my skill.zip"


def test_only_admins_upload_skills(client, user_headers, openrouter, storage):
    assert preview(client, user_headers).status_code == 403
    assert create_from(client, user_headers).status_code == 403
    assert client.post(PREVIEW, files=part(zipped(SKILL))).status_code in (401, 403)
    assert storage.objects == {}


def test_a_github_link_is_no_longer_taken(client, admin_headers):
    response = client.post(PREVIEW, json={"url": "https://github.com/BuddhistAI/skills"}, headers=admin_headers)

    assert response.status_code == 422


# Create


def test_admin_creates_an_arena_challenge_from_a_skill(client, admin_headers, openrouter):
    response = create_from(client, admin_headers)

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["prompt"] == EXPECTED_PROMPT
    assert created["scripts_enabled"] is False
    assert created["skill"]["file_name"] == "translator.zip"
    assert created["skill"]["sha256"] == hashlib.sha256(zipped(SKILL)).hexdigest()
    assert created["skill"]["name"] == "tibetan-translator"
    assert created["skill"]["url"] is None and created["skill"]["commit_sha"] is None
    assert not {"snapshot_key", "upload_key", "data"} & set(created["skill"])
    assert listed(client)[created["id"]] == created


def stored_files(storage, arena_challenge_id):
    """The stored snapshot's key, and the stored upload's."""
    snapshot = f"evalai/private/arena/skills/{arena_challenge_id}.zip"
    assert snapshot in storage.objects
    [upload] = set(storage.objects) - {snapshot}
    return snapshot, upload


def test_creating_stores_a_private_snapshot_of_every_imported_file(client, admin_headers, openrouter, storage):
    created = create_from(client, admin_headers, zipped(SKILL, folder="translator/")).json()

    snapshot, _ = stored_files(storage, created["id"])
    with zipfile.ZipFile(io.BytesIO(storage.get(snapshot))) as archive:
        assert sorted(archive.namelist()) == list(IMPORTED)
        assert archive.read("scripts/segment.py") == b"print('segments')\n"


@pytest.mark.parametrize("challenge_type", ["translation", "question_answer"])
def test_creating_stores_the_zip_as_it_was_uploaded(client, admin_headers, openrouter, storage, challenge_type):
    data = zipped(SKILL, folder="translator/")

    response = create_from(client, admin_headers, data, type=challenge_type)

    assert response.status_code == 201, response.text
    created = response.json()
    _, upload = stored_files(storage, created["id"])
    assert re.fullmatch(rf"evalai/private/arena/challenges/{created['id']}/[0-9a-f]{{32}}/skill\.zip", upload)
    assert storage.get(upload) == data
    assert storage.content_types[upload] == "application/zip"
    assert created["type"] == challenge_type


def test_a_written_prompt_has_no_skill(client, admin_headers, openrouter, storage):
    response = client.post("/arena/challenges", json=arena_challenge_fields(), headers=admin_headers)

    assert response.status_code == 201, response.text
    assert response.json()["skill"] is None
    assert storage.objects == {}


def test_a_written_prompt_needs_the_prompt(client, admin_headers, openrouter):
    fields = arena_challenge_fields()
    del fields["prompt"]

    assert client.post("/arena/challenges", json=fields, headers=admin_headers).status_code == 422


@pytest.mark.parametrize(
    "fields, named",
    [
        ("not json", "fields"),
        (json.dumps({**arena_challenge_fields(), "prompt": "Both."}), "prompt"),
        (json.dumps({"name": "No models"}), "model_ids"),
        (json.dumps({key: ["one/model"] if key == "model_ids" else value
                     for key, value in arena_challenge_fields().items() if key != "prompt"}), "model_ids"),
    ],
)
def test_wrong_fields_are_refused_by_name(client, admin_headers, openrouter, storage, fields, named):
    response = client.post(CREATE, data={"fields": fields}, files=part(zipped(SKILL)), headers=admin_headers)

    assert response.status_code == 422, response.text
    assert named in [error["loc"][-1] for error in response.json()["detail"]]
    assert storage.objects == {}


def test_a_bad_zip_creates_nothing(client, admin_headers, openrouter, storage):
    refusal(create_from(client, admin_headers, b"not a zip"))

    assert listed(client) == {} and storage.objects == {}


def test_a_refused_create_leaves_no_snapshot(client, admin_headers, model_gateway, storage):
    refusal(create_from(client, admin_headers))  # OpenRouter lists none of the starting models

    assert storage.objects == {}


def test_a_failed_upload_leaves_nothing_stored(client, admin_headers, openrouter, storage, monkeypatch):
    put = storage.put

    def failing(key, *args, **kwargs):
        if key.endswith("/skill.zip"):
            raise RuntimeError("S3 is down")
        put(key, *args, **kwargs)

    monkeypatch.setattr(storage, "put", failing)
    with pytest.raises(RuntimeError, match="S3 is down"):
        create_from(client, admin_headers)

    assert storage.objects == {} and listed(client) == {}


def test_deleting_an_arena_challenge_removes_its_files(client, admin_headers, openrouter, storage):
    created = create_from(client, admin_headers).json()
    assert len(storage.objects) == 2

    assert client.delete(f"/arena/challenges/{created['id']}", headers=admin_headers).status_code == 204
    assert storage.objects == {}


def test_battles_use_the_skills_prompt(client, admin_headers, user_headers, openrouter, battle_worker, model_gateway):
    created = create_from(client, admin_headers).json()

    started = start_battle(client, user_headers, created["id"])
    assert started.status_code == 202, started.text
    battle_worker.drain()

    assert {call.system for call in model_gateway.calls} == {EXPECTED_PROMPT}
    assert len(model_gateway.calls) == len(STARTING_POOL)


def test_a_challenge_imported_from_github_before_still_shows_its_commit(client, admin_headers, openrouter, db):
    created = create_from(client, admin_headers).json()
    challenge = db.get(ArenaChallenge, created["id"])
    challenge.skill_source = {
        "url": "https://github.com/o/r/tree/" + "a" * 40, "owner": "o", "repo": "r", "path": "", "ref": "main",
        "commit_sha": "a" * 40, "name": "old", "license": None, "files": [], "snapshot_key": "evalai/private/x.zip",
    }
    db.commit()

    skill = listed(client)[created["id"]]["skill"]

    assert (skill["owner"], skill["commit_sha"], skill["file_name"]) == ("o", "a" * 40, None)
