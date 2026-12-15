"""Arena Skills: an Arena Prompt made from a skill, instead of one an admin
writes by hand.

    skill = load_from_zip(zip_bytes, "my-skill.zip")   # an admin's upload

    link = parse_link("https://github.com/owner/repo/tree/main/skills/x")
    skill = load_from_link(source, link)   # the contributor Studio's way in

A skill is a folder holding a ``SKILL.md`` (optional YAML frontmatter with
``name``, ``description`` and ``license``, then the instructions) and any
other files. Loading it makes:

- the **Arena Prompt**: the body of ``SKILL.md``, followed by every
  reference file (``.md``, ``.txt``, ``.json``, ``.jsonl``, ``.yaml``,
  ``.yml``, ``.csv``) under a ``# <path>`` heading, in path order;
- the **snapshot**: a zip of every file imported, scripts included, which
  is stored privately when the Arena Challenge is created. An uploaded zip is
  stored next to it exactly as it was uploaded.

Scripts (``.py``, ``.sh``, ``.js``, ``.ts``) are imported into the snapshot
but not into the prompt. Where the Arena Challenge lets models run them, they
run in a sandbox, from the snapshot (``service.script_tool``). License files, hidden
files, symlinks, submodules and any other file type are skipped. An Arena
Challenge never changes (ADR 0002): it keeps its own snapshot, so neither a
newer zip nor a later push to the repo touches it. To use a newer version of
a skill, create a new Arena Challenge.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import urlparse

import yaml

from ports.skill_source import SkillSource, SkillSourceNotFound, TreeEntry
from service.skill_zip import MAX_ZIP_BYTES, check_skill_zip, published_path

SKILL_FILE = "SKILL.md"
REFERENCE_EXTENSIONS = (".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".csv")
SCRIPT_EXTENSIONS = (".py", ".sh", ".js", ".ts")
LICENSE_NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE")
"""File names (any extension) of license texts: shown, never imported, so
the legal text does not go into every Battle's prompt."""
MAX_FILES = 100
"""The most files one skill may import (skipped files aside)."""
MAX_SKILL_BYTES = 2 * 1024 * 1024
"""The most bytes one skill's imported files may hold together."""
MAX_PROMPT_CHARACTERS = 200_000
"""The longest Arena Prompt a skill may make: SKILL.md and its reference
files together. Every Battle sends the whole prompt to both models."""
MAX_PATH_CHARACTERS = 300
"""The longest path of an imported file the script runner accepts."""
MAX_FILE_NAME_CHARACTERS = 200
"""How much of an uploaded zip's own name is kept."""
MAX_REF_SEGMENTS = 5
"""A branch name may hold ``/`` (``feature/x``), so a link's ref is found by
trying its first 1, 2, ... segments; at most this many."""

_NAME = r"[A-Za-z0-9_.-]+"
_SHA = re.compile(r"^[0-9a-f]{40}$")


class InvalidSkillLink(ValueError):
    """The link is not a GitHub link to a repo, a folder or a SKILL.md."""


class InvalidSkill(ValueError):
    """Not a skill Arena can import: an unsafe or broken zip, no SKILL.md,
    too many or too big files, a prompt that is too long, or text that is
    not UTF-8."""


@dataclass(frozen=True)
class SkillLink:
    """A parsed GitHub link. ``rest`` is what follows ``tree/`` or ``blob/``
    (the ref, then the path; which part is which is not known yet)."""

    owner: str
    repo: str
    rest: Tuple[str, ...] = ()
    is_file: bool = False


@dataclass(frozen=True)
class SkillPin:
    """Where a skill lives, pinned to one commit."""

    owner: str
    repo: str
    path: str
    commit_sha: str
    ref: Optional[str] = None

    @property
    def url(self) -> str:
        """The folder on GitHub at the pinned commit."""
        base = f"https://github.com/{self.owner}/{self.repo}/tree/{self.commit_sha}"
        return f"{base}/{self.path}" if self.path else base

    def record(self) -> dict:
        return {
            "url": self.url,
            "owner": self.owner,
            "repo": self.repo,
            "path": self.path,
            "ref": self.ref,
            "commit_sha": self.commit_sha,
        }


@dataclass(frozen=True)
class SkillUpload:
    """The zip a skill was uploaded as: its name, its bytes, and their
    SHA-256, which says whether two uploads were the same."""

    file_name: str
    sha256: str
    data: bytes = field(repr=False)

    def record(self) -> dict:
        return {"file_name": self.file_name, "sha256": self.sha256}


@dataclass(frozen=True)
class SkillFile:
    """One file of the skill folder and what the import does with it.

    ``role``: ``instructions`` (SKILL.md), ``reference`` (added to the
    prompt), ``script`` (kept in the snapshot, for models to run) or ``skipped``
    (``note`` says why).
    """

    path: str
    size: int
    role: str
    note: Optional[str] = None


@dataclass
class ImportedSkill:
    origin: Union[SkillPin, SkillUpload]
    name: Optional[str]
    description: Optional[str]
    license: Optional[str]
    prompt: str
    files: List[SkillFile]
    contents: Dict[str, bytes] = field(repr=False)

    def snapshot(self) -> bytes:
        """Every imported file, zipped, by its path in the skill folder."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(self.contents):
                archive.writestr(path, self.contents[path])
        return buffer.getvalue()

    def record(self, snapshot_key: str, upload_key: Optional[str] = None) -> dict:
        """What the Arena Challenge keeps about its skill (``skill_source``);
        ``upload_key`` is where the zip it was uploaded as is stored."""
        return {
            **self.origin.record(),
            "name": self.name,
            "license": self.license,
            "files": [file.__dict__ for file in self.files],
            "snapshot_key": snapshot_key,
            **({"upload_key": upload_key} if upload_key is not None else {}),
        }


def read_snapshot(snapshot: bytes) -> Dict[str, bytes]:
    """The files ``ImportedSkill.snapshot`` zipped, by their path."""
    with zipfile.ZipFile(io.BytesIO(snapshot)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def load_from_zip(data: bytes, file_name: str, *, alternate_instructions=False) -> ImportedSkill:
    """The skill in an uploaded zip: ``SKILL.md`` and its files at the top
    of the zip, or all inside one folder, as zipping a folder makes it.
    Nothing is written to disk.

    Raises:
        InvalidSkill: The zip is unsafe, broken or too big; it holds no
            SKILL.md there; or see ``_build``.
    """
    problems = check_skill_zip(data, published=False)
    if problems:
        raise InvalidSkill("The zip cannot be used: " + "; ".join(problem.message for problem in problems) + ".")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = {
            path: info for info in archive.infolist() if (path := published_path(info)) is not None
        }
        if alternate_instructions and not any(path.split("/")[-1] == SKILL_FILE for path in entries):
            # Validate the original archive first. Normalize only one unambiguous
            # entry point, retaining the source hash in SkillUpload.
            candidates = [path for path in entries if path.split("/")[-1] in ("CLAUDE.md", "AGENTS.md", "INSTRUCTIONS.md")]
            if len(candidates) == 1:
                name = candidates[0]
                entries[name.rpartition("/")[0] + name.rpartition("/")[1] + SKILL_FILE] = entries.pop(name)
        folder = _skill_folder(list(entries))
        return _build(
            SkillUpload(_file_name(file_name), hashlib.sha256(data).hexdigest(), data),
            [
                TreeEntry(path[len(folder):], info.file_size)
                for path, info in entries.items()
                if path.startswith(folder)
            ],
            lambda path: archive.read(entries[folder + path]),
        )


def _skill_folder(paths: List[str]) -> str:
    """Where the skill starts in a zip with these files: ``""``, or its one
    folder and a ``/``. Hidden files next to that folder do not matter."""
    if SKILL_FILE in paths:
        return ""
    tops = {path.split("/")[0] for path in paths if not path.startswith(".")}
    if len(tops) == 1:
        folder = f"{tops.pop()}/"
        if folder + SKILL_FILE in paths:
            return folder
    raise InvalidSkill(
        f"There is no {SKILL_FILE} at the top of the zip or in its only folder. Zip the one folder that holds it."
    )


def _file_name(name: str) -> str:
    """An uploaded file's own name, without any folder, for display only."""
    shown = "".join(character for character in re.split(r"[/\\]", name)[-1] if character.isprintable()).strip()
    return shown[:MAX_FILE_NAME_CHARACTERS] or "skill.zip"


def parse_link(url: str) -> SkillLink:
    """Read a GitHub link to a repo, a folder in it, or its SKILL.md.

    Accepted: ``https://github.com/<owner>/<repo>``, and that followed by
    ``/tree/<ref>/<folder>`` or ``/blob/<ref>/<folder>/SKILL.md``. A query,
    a fragment, a trailing ``/`` or ``.git`` is ignored.

    Raises:
        InvalidSkillLink: Any other link.
    """
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or parsed.netloc.lower() not in ("github.com", "www.github.com"):
        raise InvalidSkillLink("Paste a link that starts with https://github.com/.")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or not all(re.fullmatch(_NAME, part) for part in parts[:2]):
        raise InvalidSkillLink("The link needs an owner and a repo, e.g. https://github.com/owner/repo.")
    owner, repo = parts[0], parts[1].removesuffix(".git")
    if len(parts) == 2:
        return SkillLink(owner, repo)
    if parts[2] not in ("tree", "blob") or len(parts) < 4:
        raise InvalidSkillLink("Link the skill's folder (…/tree/<branch>/<folder>) or its SKILL.md.")
    if any(part in (".", "..") for part in parts[3:]):
        raise InvalidSkillLink("The link's path may not contain '.' or '..'.")
    return SkillLink(owner, repo, tuple(parts[3:]), is_file=parts[2] == "blob")


def load_from_link(source: SkillSource, link: SkillLink) -> ImportedSkill:
    """The skill the link points to, read at the commit its branch or tag
    points to right now.

    Raises:
        InvalidSkillLink: It links a file other than SKILL.md.
        InvalidSkill: See ``load_pinned``.
        SkillSourceNotFound: No such repo, branch, tag or folder.
        SkillSourceError: GitHub could not be read.
    """
    ref, commit_sha, path = _resolve(source, link)
    if link.is_file:
        file = PurePosixPath(path)
        if file.name != SKILL_FILE:
            raise InvalidSkillLink(f"The link points to {file.name}; link the skill's folder or its {SKILL_FILE}.")
        path = str(file.parent) if str(file.parent) != "." else ""
    return load_pinned(source, SkillPin(link.owner, link.repo, path, commit_sha, ref))


def load_pinned(source: SkillSource, pin: SkillPin) -> ImportedSkill:
    """The skill in folder ``pin.path`` at commit ``pin.commit_sha``.

    Raises:
        InvalidSkill: No SKILL.md in the folder, or see ``_build``.
        SkillSourceNotFound: No such repo or commit.
        SkillSourceError: GitHub could not be read.
    """
    if not _SHA.match(pin.commit_sha):
        raise InvalidSkill("The commit must be a full 40-character SHA.")
    folder = pin.path.strip("/")
    entries = _in_folder(source.list_files(pin.owner, pin.repo, pin.commit_sha), folder)
    where = f"'{folder}'" if folder else "the repo's root folder"
    if not any(entry.path == SKILL_FILE and entry.kind == "file" for entry in entries):
        raise InvalidSkill(f"There is no {SKILL_FILE} in {where}. Link the folder that holds it.")
    prefix = f"{folder}/" if folder else ""
    return _build(
        SkillPin(pin.owner, pin.repo, folder, pin.commit_sha, pin.ref),
        entries,
        lambda path: source.read_file(pin.owner, pin.repo, pin.commit_sha, prefix + path),
    )


def _build(
    origin: Union[SkillPin, SkillUpload], entries: List[TreeEntry], read: Callable[[str], bytes]
) -> ImportedSkill:
    """The skill made of ``entries``, its folder's files; only those that
    are imported are ``read``.

    Raises:
        InvalidSkill: Too many files, too many bytes, a path that is too
            long, text that is not UTF-8, or a prompt that is empty or too
            long.
    """
    files = sorted((_classify(entry) for entry in entries), key=lambda file: file.path)
    imported = [file for file in files if file.role != "skipped"]
    if len(imported) > MAX_FILES:
        raise InvalidSkill(f"The skill has {len(imported)} files to import; the limit is {MAX_FILES}.")
    total = sum(file.size for file in imported)
    if total > MAX_SKILL_BYTES:
        raise InvalidSkill(
            f"The skill's files hold {total / 1024 / 1024:.1f} MB; the limit is "
            f"{MAX_SKILL_BYTES // 1024 // 1024} MB."
        )
    too_long = next((file.path for file in imported if len(file.path) > MAX_PATH_CHARACTERS), None)
    if too_long is not None:
        raise InvalidSkill(f"'{too_long[:60]}...': a path may have at most {MAX_PATH_CHARACTERS} characters.")
    contents = {file.path: read(file.path) for file in imported}
    metadata, body = split_frontmatter(_text(contents, SKILL_FILE))
    references = {file.path: _text(contents, file.path) for file in imported if file.role == "reference"}
    prompt = compose_prompt(body, references)
    if not prompt.strip():
        raise InvalidSkill(f"{SKILL_FILE} has no instructions.")
    if len(prompt) > MAX_PROMPT_CHARACTERS:
        raise InvalidSkill(
            f"SKILL.md and its reference files make a prompt of {len(prompt):,} characters; the limit is "
            f"{MAX_PROMPT_CHARACTERS:,}. Remove reference files from the skill, or use a smaller one."
        )
    return ImportedSkill(
        origin=origin,
        name=_string(metadata.get("name")),
        description=_string(metadata.get("description")),
        license=_string(metadata.get("license")),
        prompt=prompt,
        files=files,
        contents=contents,
    )


def split_frontmatter(text: str) -> Tuple[dict, str]:
    """SKILL.md's YAML frontmatter (``{}`` if none, or if it is not valid
    YAML mapping) and the text after it."""
    match = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", text, re.DOTALL)
    if match is None:
        return {}, text
    try:
        metadata = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        metadata = None
    return (metadata if isinstance(metadata, dict) else {}), text[match.end():]


def compose_prompt(body: str, references: Dict[str, str]) -> str:
    """The Arena Prompt: the instructions, then each reference file under a
    heading naming its path."""
    parts = [body.strip()]
    for path in sorted(references):
        parts.append(f"# {path}\n\n{references[path].strip()}")
    return "\n\n---\n\n".join(part for part in parts if part)


def _resolve(source: SkillSource, link: SkillLink) -> Tuple[Optional[str], str, str]:
    """The link's ref, the commit it names, and the path after it. A ref
    may hold ``/``, so the shortest prefix of ``rest`` GitHub knows wins."""
    if not link.rest:
        return None, source.resolve_commit(link.owner, link.repo, None), ""
    for size in range(1, min(len(link.rest), MAX_REF_SEGMENTS) + 1):
        ref = "/".join(link.rest[:size])
        try:
            commit_sha = source.resolve_commit(link.owner, link.repo, ref)
        except SkillSourceNotFound:
            continue
        return ref, commit_sha, "/".join(link.rest[size:])
    raise SkillSourceNotFound(f"{link.owner}/{link.repo}: no branch, tag or commit '{link.rest[0]}'")


def _in_folder(entries: List[TreeEntry], folder: str) -> List[TreeEntry]:
    """The entries inside ``folder``, with paths relative to it."""
    if not folder:
        return list(entries)
    prefix = folder + "/"
    return [
        TreeEntry(entry.path[len(prefix):], entry.size, entry.kind)
        for entry in entries
        if entry.path.startswith(prefix)
    ]


def _classify(entry: TreeEntry) -> SkillFile:
    path = PurePosixPath(entry.path)
    if entry.kind != "file":
        return SkillFile(entry.path, entry.size, "skipped", f"{entry.kind}s are not imported")
    if any(part.startswith(".") for part in path.parts):
        return SkillFile(entry.path, entry.size, "skipped", "hidden files are not imported")
    if entry.path == SKILL_FILE:
        return SkillFile(entry.path, entry.size, "instructions")
    if path.stem.upper() in LICENSE_NAMES:
        return SkillFile(entry.path, entry.size, "skipped", "license files are not added to the prompt")
    extension = path.suffix.lower()
    if extension in REFERENCE_EXTENSIONS:
        return SkillFile(entry.path, entry.size, "reference")
    if extension in SCRIPT_EXTENSIONS:
        return SkillFile(entry.path, entry.size, "script")
    shown = f"'{extension}'" if extension else "without an extension"
    return SkillFile(entry.path, entry.size, "skipped", f"files {shown} are not imported")


def _text(contents: Dict[str, bytes], path: str) -> str:
    try:
        text = contents[path].decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InvalidSkill(f"'{path}' is not UTF-8 text.") from None
    if "\0" in text:  # the database cannot store it
        raise InvalidSkill(f"'{path}' is not a text file.")
    return text


def _string(value: object) -> Optional[str]:
    """A frontmatter value as a stripped string, or None if empty or absent."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None
