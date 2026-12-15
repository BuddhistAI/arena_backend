"""Skills read from GitHub, as the contributor Studio imports them
(``arena_skills.load_from_link``): the linked folder at the commit its branch
points to now. What a skill makes of its files is the same for an uploaded
zip; ``test_arena_skill_upload`` tests that.

GitHub is the in-memory ``skill_source``.
"""

import pytest

from ports.skill_source import SkillSourceError, SkillSourceNotFound, TreeEntry
from service import arena_skills
from service.arena_skills import InvalidSkill, InvalidSkillLink, SkillPin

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


def load(source, url=LINK):
    return arena_skills.load_from_link(source, arena_skills.parse_link(url))


def test_a_link_is_pinned_to_the_commit_and_makes_the_prompt(github):
    skill = load(github)

    assert skill.origin == SkillPin("BuddhistAI", "skills", "skills/translator", SHA, "main")
    assert (skill.name, skill.license) == ("tibetan-translator", "MIT")
    assert skill.prompt == EXPECTED_PROMPT
    assert sorted(skill.contents) == ["SKILL.md", "reference/glossary.md", "scripts/segment.py"]


def test_its_record_says_where_on_github_it_is(github):
    record = load(github).record("the-key")

    assert record["url"] == f"https://github.com/BuddhistAI/skills/tree/{SHA}/skills/translator"
    assert record["commit_sha"] == SHA and record["snapshot_key"] == "the-key"


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/BuddhistAI/skills/blob/main/skills/translator/SKILL.md",
        "https://github.com/BuddhistAI/skills/tree/main/skills/translator/",
        "https://github.com/BuddhistAI/skills/tree/main/skills/translator?tab=readme#top",
        f"https://www.github.com/BuddhistAI/skills/tree/{SHA}/skills/translator",
    ],
)
def test_the_folder_its_skill_md_or_a_commit_can_be_linked(github, url):
    origin = load(github, url).origin

    assert (origin.path, origin.commit_sha) == ("skills/translator", SHA)


def test_a_link_to_the_repo_reads_the_default_branchs_root_folder(skill_source):
    skill_source.add_repo("someone", "one-skill", {"SKILL.md": "Answer in Tibetan."}, sha=SHA)

    skill = load(skill_source, "https://github.com/someone/one-skill.git")

    assert skill.origin == SkillPin("someone", "one-skill", "", SHA, None)
    assert skill.prompt == "Answer in Tibetan."


def test_a_branch_name_with_a_slash_is_found(skill_source):
    skill_source.add_repo("someone", "skills", {"x/SKILL.md": "Translate."}, sha=SHA, branch="feature/new")

    origin = load(skill_source, "https://github.com/someone/skills/tree/feature/new/x").origin

    assert (origin.ref, origin.path) == ("feature/new", "x")


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/BuddhistAI/skills",
        "github.com/BuddhistAI/skills",
        "https://github.com/BuddhistAI",
        "https://github.com/BuddhistAI/skills/pulls",
        "https://github.com/BuddhistAI/skills/tree/main/../secrets",
        "https://github.com/BuddhistAI/skills/blob/main/skills/translator/reference/glossary.md",
    ],
)
def test_a_link_that_is_not_to_a_skill_on_github_is_refused(github, url):
    with pytest.raises(InvalidSkillLink):
        load(github, url)


def test_a_folder_without_skill_md_is_refused(github):
    with pytest.raises(InvalidSkill, match="There is no SKILL.md in 'skills'"):
        load(github, "https://github.com/BuddhistAI/skills/tree/main/skills")


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/BuddhistAI/nowhere",
        "https://github.com/BuddhistAI/skills/tree/no-such-branch/skills/translator",
    ],
)
def test_a_repo_or_branch_github_does_not_have_is_not_found(github, url):
    with pytest.raises(SkillSourceNotFound):
        load(github, url)


def test_a_github_failure_is_passed_on(github):
    github.fail_with = SkillSourceError("rate limit")

    with pytest.raises(SkillSourceError, match="rate limit"):
        load(github)


def test_symlinks_and_submodules_are_skipped(skill_source):
    skill_source.add_repo("someone", "links", {"SKILL.md": "Translate."}, sha=SHA)
    skill_source.repos[("someone", "links")].others[SHA] = [
        TreeEntry("secrets.md", 0, "symlink"),
        TreeEntry("vendor", 0, "submodule"),
    ]

    roles = {file.path: file.role for file in load(skill_source, "https://github.com/someone/links").files}

    assert roles == {"SKILL.md": "instructions", "secrets.md": "skipped", "vendor": "skipped"}
