"""Arena Challenges from a skill on GitHub: instead of writing the Arena
Prompt, an admin pastes a link to a skill folder. The preview reads it at
the commit its branch points to now and shows the prompt it makes (SKILL.md,
then its reference files) and what happens to each file. Creating with the
returned pin reads the same commit again, so a later push never changes the
Arena Challenge (ADR 0002), and stores a snapshot of the files privately.

GitHub is the in-memory ``skill_source``; OpenRouter the in-memory
``model_gateway``.
"""

import io
import zipfile

import pytest

from ports.skill_source import SkillSourceError, TreeEntry
from service import arena_skills
from test_arena_challenges import (  # noqa: F401  (openrouter is a fixture)
    STARTING_POOL,
    arena_challenge_fields,
    listed,
    openrouter,
)
from test_battle_start import start_battle

SHA = "a" * 40
NEWER_SHA = "b" * 40
SKILL_MD = """---
name: tibetan-translator
description: Translates Tibetan Buddhist texts into English.
license: MIT
---

# Tibetan translator

Translate the text into English. Use the glossary.
"""
SKILL = {
    "skills/translator/SKILL.md": SKILL_MD,
    "skills/translator/reference/glossary.md": "byang chub sems dpa: bodhisattva\n",
    "skills/translator/scripts/segment.py": "print('segments')\n",
    "skills/translator/logo.png": b"\x89PNG",
    "skills/translator/.env": "SECRET=1",
    "skills/other/SKILL.md": "Another skill.",
    "README.md": "The repo's readme.",
}
LINK = "https://github.com/BuddhistAI/skills/tree/main/skills/translator"
EXPECTED_PROMPT = (
    "# Tibetan translator\n\nTranslate the text into English. Use the glossary."
    "\n\n---\n\n# reference/glossary.md\n\nbyang chub sems dpa: bodhisattva"
)


@pytest.fixture
def github(skill_source):
    """GitHub, holding the ``BuddhistAI/skills`` repo at ``SHA`` on main."""
    skill_source.add_repo("BuddhistAI", "skills", SKILL, sha=SHA)
    return skill_source


def preview(client, headers, url=LINK):
    return client.post("/arena/challenges/skill-preview", json={"url": url}, headers=headers)


def create_from(client, headers, pin, **overrides):
    fields = arena_challenge_fields(skill=pin, **overrides)
    del fields["prompt"]
    return client.post("/arena/challenges", json=fields, headers=headers)


# Preview


def test_preview_pins_the_commit_and_makes_the_prompt_from_skill_md_and_its_references(
    client, admin_headers, github
):
    response = preview(client, admin_headers)

    assert response.status_code == 200, response.text
    skill = response.json()
    assert skill["pin"] == {
        "owner": "BuddhistAI",
        "repo": "skills",
        "path": "skills/translator",
        "commit_sha": SHA,
        "ref": "main",
    }
    assert skill["url"] == f"https://github.com/BuddhistAI/skills/tree/{SHA}/skills/translator"
    assert skill["name"] == "tibetan-translator"
    assert skill["description"] == "Translates Tibetan Buddhist texts into English."
    assert skill["license"] == "MIT"
    assert skill["prompt"] == EXPECTED_PROMPT


def test_preview_says_what_happens_to_each_file_of_the_folder(client, admin_headers, github):
    files = {file["path"]: file for file in preview(client, admin_headers).json()["files"]}

    assert {path: file["role"] for path, file in files.items()} == {
        "SKILL.md": "instructions",
        "reference/glossary.md": "reference",
        "scripts/segment.py": "script",
        "logo.png": "skipped",
        ".env": "skipped",
    }
    assert files["logo.png"]["note"] == "files '.png' are not imported"
    assert files[".env"]["note"] == "hidden files are not imported"
    assert files["SKILL.md"]["size"] == len(SKILL_MD.encode())


def test_preview_stores_nothing(client, admin_headers, github, storage):
    preview(client, admin_headers)

    assert listed(client) == {}
    assert storage.objects == {}


@pytest.mark.parametrize(
    "url",
    [
        f"https://github.com/BuddhistAI/skills/blob/main/skills/translator/SKILL.md",
        f"https://github.com/BuddhistAI/skills/tree/main/skills/translator/",
        f"https://github.com/BuddhistAI/skills/tree/main/skills/translator?tab=readme#top",
        f"https://www.github.com/BuddhistAI/skills/tree/{SHA}/skills/translator",
    ],
)
def test_preview_accepts_the_folder_its_skill_md_or_a_commit(client, admin_headers, github, url):
    response = preview(client, admin_headers, url)

    assert response.status_code == 200, response.text
    assert response.json()["pin"]["path"] == "skills/translator"
    assert response.json()["pin"]["commit_sha"] == SHA


def test_a_link_to_the_repo_reads_the_default_branchs_root_folder(client, admin_headers, skill_source):
    skill_source.add_repo("someone", "one-skill", {"SKILL.md": "Answer in Tibetan."}, sha=SHA)

    response = preview(client, admin_headers, "https://github.com/someone/one-skill.git")

    assert response.status_code == 200, response.text
    assert response.json()["pin"] == {
        "owner": "someone",
        "repo": "one-skill",
        "path": "",
        "commit_sha": SHA,
        "ref": None,
    }
    assert response.json()["prompt"] == "Answer in Tibetan."


def test_a_branch_name_with_a_slash_is_found(client, admin_headers, skill_source):
    skill_source.add_repo("someone", "skills", {"x/SKILL.md": "Translate."}, sha=SHA, branch="feature/new")

    response = preview(client, admin_headers, "https://github.com/someone/skills/tree/feature/new/x")

    assert response.status_code == 200, response.text
    assert response.json()["pin"]["ref"] == "feature/new"
    assert response.json()["pin"]["path"] == "x"


def test_a_skill_md_without_frontmatter_has_no_name_and_is_the_whole_prompt(client, admin_headers, skill_source):
    skill_source.add_repo("someone", "plain", {"SKILL.md": "Just translate.\n"}, sha=SHA)

    skill = preview(client, admin_headers, "https://github.com/someone/plain").json()

    assert skill["name"] is None
    assert skill["description"] is None
    assert skill["prompt"] == "Just translate."


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/BuddhistAI/skills",
        "github.com/BuddhistAI/skills",
        "https://github.com/BuddhistAI",
        "https://github.com/BuddhistAI/skills/pulls",
        "https://github.com/BuddhistAI/skills/tree/main/../secrets",
    ],
)
def test_preview_refuses_a_link_that_is_not_to_a_skill_on_github(client, admin_headers, github, url):
    response = preview(client, admin_headers, url)

    assert response.status_code == 400, response.text


def test_preview_refuses_a_link_to_a_file_other_than_skill_md(client, admin_headers, github):
    response = preview(
        client, admin_headers, "https://github.com/BuddhistAI/skills/blob/main/skills/translator/reference/glossary.md"
    )

    assert response.status_code == 400
    assert "glossary.md" in response.json()["detail"]


def test_preview_refuses_a_folder_without_skill_md(client, admin_headers, github):
    response = preview(client, admin_headers, "https://github.com/BuddhistAI/skills/tree/main/skills")

    assert response.status_code == 400
    assert response.json()["detail"] == "There is no SKILL.md in 'skills'. Link the folder that holds it."


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/BuddhistAI/nowhere",
        "https://github.com/BuddhistAI/skills/tree/no-such-branch/skills/translator",
    ],
)
def test_preview_answers_404_for_a_repo_or_branch_github_does_not_have(client, admin_headers, github, url):
    response = preview(client, admin_headers, url)

    assert response.status_code == 404, response.text


def test_preview_answers_502_when_github_fails(client, admin_headers, github):
    github.fail_with = SkillSourceError("rate limit")

    response = preview(client, admin_headers)

    assert response.status_code == 502
    assert "rate limit" in response.json()["detail"]


def test_preview_refuses_text_that_is_not_utf8(client, admin_headers, skill_source):
    skill_source.add_repo("someone", "bad", {"SKILL.md": "Translate.", "notes.txt": b"\xff\xfe\x00bad"}, sha=SHA)

    response = preview(client, admin_headers, "https://github.com/someone/bad")

    assert response.status_code == 400
    assert response.json()["detail"] == "'notes.txt' is not UTF-8 text."


def test_preview_refuses_a_skill_whose_prompt_is_too_long(client, admin_headers, skill_source, monkeypatch):
    monkeypatch.setattr(arena_skills, "MAX_PROMPT_CHARACTERS", 20)
    skill_source.add_repo("someone", "long", {"SKILL.md": "Translate the text into English, carefully."}, sha=SHA)

    response = preview(client, admin_headers, "https://github.com/someone/long")

    assert response.status_code == 400
    assert "the limit is 20" in response.json()["detail"]


def test_preview_refuses_a_skill_with_too_many_files(client, admin_headers, skill_source, monkeypatch):
    monkeypatch.setattr(arena_skills, "MAX_FILES", 2)
    files = {"SKILL.md": "Translate.", "a.md": "a", "b.md": "b"}
    skill_source.add_repo("someone", "many", files, sha=SHA)

    response = preview(client, admin_headers, "https://github.com/someone/many")

    assert response.status_code == 400
    assert response.json()["detail"] == "The skill has 3 files to import; the limit is 2."


def test_license_files_are_not_added_to_the_prompt(client, admin_headers, skill_source):
    skill_source.add_repo("someone", "licensed", {"SKILL.md": "Translate.", "LICENSE.txt": "MIT License..."}, sha=SHA)

    skill = preview(client, admin_headers, "https://github.com/someone/licensed").json()

    assert skill["prompt"] == "Translate."
    assert [file["role"] for file in skill["files"] if file["path"] == "LICENSE.txt"] == ["skipped"]


def test_symlinks_and_submodules_are_skipped(client, admin_headers, skill_source):
    skill_source.add_repo("someone", "links", {"SKILL.md": "Translate."}, sha=SHA)
    skill_source.repos[("someone", "links")].others[SHA] = [
        TreeEntry("secrets.md", 0, "symlink"),
        TreeEntry("vendor", 0, "submodule"),
    ]

    files = {file["path"]: file for file in preview(client, admin_headers, "https://github.com/someone/links").json()["files"]}

    assert files["secrets.md"]["role"] == "skipped"
    assert files["vendor"]["role"] == "skipped"


def test_only_admins_preview_skills(client, user_headers, github):
    assert preview(client, user_headers).status_code == 403
    assert client.post("/arena/challenges/skill-preview", json={"url": LINK}).status_code in (401, 403)


# Create


def test_admin_creates_an_arena_challenge_from_a_previewed_skill(client, admin_headers, github, openrouter):
    pin = preview(client, admin_headers).json()["pin"]

    response = create_from(client, admin_headers, pin)

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["prompt"] == EXPECTED_PROMPT
    assert created["skill"]["url"] == f"https://github.com/BuddhistAI/skills/tree/{SHA}/skills/translator"
    assert created["skill"]["commit_sha"] == SHA
    assert created["skill"]["ref"] == "main"
    assert created["skill"]["name"] == "tibetan-translator"
    assert created["skill"]["license"] == "MIT"
    assert {file["path"] for file in created["skill"]["files"]} >= {"SKILL.md", "scripts/segment.py"}
    assert "snapshot_key" not in created["skill"]
    assert listed(client)[created["id"]] == created


def test_a_push_after_the_preview_does_not_change_what_is_created(client, admin_headers, github, openrouter):
    pin = preview(client, admin_headers).json()["pin"]
    github.push(
        "BuddhistAI", "skills", {"skills/translator/SKILL.md": "A different prompt."}, sha=NEWER_SHA, branch="main"
    )

    created = create_from(client, admin_headers, pin).json()

    assert created["prompt"] == EXPECTED_PROMPT
    assert created["skill"]["commit_sha"] == SHA


def test_creating_stores_a_private_snapshot_of_every_imported_file(client, admin_headers, github, openrouter, storage):
    pin = preview(client, admin_headers).json()["pin"]

    created = create_from(client, admin_headers, pin).json()

    key = f"evalai/private/arena/skills/{created['id']}.zip"
    with zipfile.ZipFile(io.BytesIO(storage.get(key))) as archive:
        assert sorted(archive.namelist()) == ["SKILL.md", "reference/glossary.md", "scripts/segment.py"]
        assert archive.read("scripts/segment.py") == b"print('segments')\n"


def test_a_written_prompt_has_no_skill(client, admin_headers, openrouter, storage):
    response = client.post("/arena/challenges", json=arena_challenge_fields(), headers=admin_headers)

    assert response.status_code == 201, response.text
    assert response.json()["skill"] is None
    assert storage.objects == {}


@pytest.mark.parametrize("both", [True, False])
def test_creating_needs_a_prompt_or_a_skill_but_not_both(client, admin_headers, github, openrouter, both):
    pin = preview(client, admin_headers).json()["pin"]
    fields = arena_challenge_fields(skill=pin) if both else arena_challenge_fields()
    if not both:
        del fields["prompt"]

    response = client.post("/arena/challenges", json=fields, headers=admin_headers)

    assert response.status_code == 422


def test_creating_with_a_pin_that_is_not_a_full_commit_sha_is_refused(client, admin_headers, github, openrouter):
    pin = {"owner": "BuddhistAI", "repo": "skills", "path": "skills/translator", "commit_sha": "main"}

    assert create_from(client, admin_headers, pin).status_code == 422


def test_creating_with_a_commit_github_does_not_have_answers_404(client, admin_headers, github, openrouter, storage):
    pin = {"owner": "BuddhistAI", "repo": "skills", "path": "skills/translator", "commit_sha": "c" * 40}

    response = create_from(client, admin_headers, pin)

    assert response.status_code == 404
    assert listed(client) == {}
    assert storage.objects == {}


def test_a_refused_create_leaves_no_snapshot(client, admin_headers, github, model_gateway, storage):
    pin = preview(client, admin_headers).json()["pin"]

    response = create_from(client, admin_headers, pin)  # OpenRouter lists none of the starting models

    assert response.status_code == 400
    assert storage.objects == {}


def test_deleting_an_arena_challenge_removes_its_snapshot(client, admin_headers, github, openrouter, storage):
    pin = preview(client, admin_headers).json()["pin"]
    created = create_from(client, admin_headers, pin).json()

    response = client.delete(f"/arena/challenges/{created['id']}", headers=admin_headers)

    assert response.status_code == 204
    assert storage.objects == {}


def test_battles_use_the_imported_prompt(
    client, admin_headers, user_headers, github, openrouter, battle_worker, model_gateway
):
    pin = preview(client, admin_headers).json()["pin"]
    created = create_from(client, admin_headers, pin).json()

    started = start_battle(client, user_headers, created["id"])
    assert started.status_code == 202, started.text
    battle_worker.drain()

    systems = {call.system for call in model_gateway.calls}
    assert systems == {EXPECTED_PROMPT}
    assert len(model_gateway.calls) == len(STARTING_POOL)
