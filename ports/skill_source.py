"""Skill source port: read a skill folder from a GitHub repo at one commit.

Operations:

- ``resolve_commit(owner, repo, ref)``: the full commit SHA that a branch,
  tag or SHA names right now (``ref`` None: the default branch). Raises
  ``SkillSourceNotFound`` when the repo or the ref does not exist.
- ``list_files(owner, repo, commit_sha)``: every entry of the repo's tree at
  that commit, as ``TreeEntry`` (path, size, kind). Nothing is downloaded.
- ``read_file(owner, repo, commit_sha, path)``: one file's bytes.

A commit SHA never changes what it points to, so everything read at one is
the same on every read; that is what pins an imported skill (ADR 0002).

In production ``get_skill_source`` returns ``GitHubSkillSource``: the GitHub
REST API for the commit and the tree, ``raw.githubusercontent.com`` for file
contents. ``GITHUB_TOKEN`` is optional: without it only public repos can be
read, and GitHub allows 60 API calls an hour per IP (an import makes 2 or 3).
Tests override the dependency with ``InMemorySkillSource``.
"""

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional, Protocol, Tuple

import requests

API_URL = "https://api.github.com"
RAW_URL = "https://raw.githubusercontent.com"
API_VERSION = "2022-11-28"
REQUEST_TIMEOUT_SECONDS = 20


class SkillSourceError(Exception):
    """GitHub could not be read (outage, rate limit, permissions...)."""


class SkillSourceNotFound(SkillSourceError):
    """The repo, the branch or tag, or the file does not exist, or is
    private and the token cannot read it."""


@dataclass(frozen=True)
class TreeEntry:
    """One entry of a repo's tree.

    Attributes:
        path: From the repo root, with ``/`` separators.
        size: Bytes; 0 for anything but a file.
        kind: ``file``, ``symlink`` or ``submodule``. Folders are not listed.
    """

    path: str
    size: int
    kind: str = "file"


class SkillSource(Protocol):
    def resolve_commit(self, owner: str, repo: str, ref: Optional[str]) -> str: ...

    def list_files(self, owner: str, repo: str, commit_sha: str) -> List[TreeEntry]: ...

    def read_file(self, owner: str, repo: str, commit_sha: str, path: str) -> bytes: ...


class GitHubSkillSource:
    """Reads public repos, and private ones ``token`` can read."""

    def __init__(self, token: Optional[str] = None, session: Optional[requests.Session] = None) -> None:
        self.token = token
        self.session = session or requests.Session()

    def resolve_commit(self, owner: str, repo: str, ref: Optional[str]) -> str:
        if ref is None:
            ref = self._api(f"/repos/{owner}/{repo}").json()["default_branch"]
        response = self._api(
            f"/repos/{owner}/{repo}/commits/{ref}", accept="application/vnd.github.sha"
        )
        return response.text.strip()

    def list_files(self, owner: str, repo: str, commit_sha: str) -> List[TreeEntry]:
        tree = self._api(f"/repos/{owner}/{repo}/git/trees/{commit_sha}?recursive=1").json()
        if tree.get("truncated"):
            raise SkillSourceError(
                f"{owner}/{repo} is too big for GitHub to list in one call; link a smaller repo."
            )
        return [entry for item in tree.get("tree", []) if (entry := _tree_entry(item)) is not None]

    def read_file(self, owner: str, repo: str, commit_sha: str, path: str) -> bytes:
        url = f"{RAW_URL}/{owner}/{repo}/{commit_sha}/{path}"
        return self._get(url, {}).content

    def _api(self, path: str, accept: str = "application/vnd.github+json") -> requests.Response:
        return self._get(f"{API_URL}{path}", {"Accept": accept, "X-GitHub-Api-Version": API_VERSION})

    def _get(self, url: str, headers: Dict[str, str]) -> requests.Response:
        if self.token:
            headers = {**headers, "Authorization": f"Bearer {self.token}"}
        try:
            response = self.session.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
        except requests.RequestException as exc:
            raise SkillSourceError(f"GitHub could not be reached: {exc}") from exc
        if response.status_code in (404, 422):
            raise SkillSourceNotFound(url)
        if response.status_code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
            raise SkillSourceError(
                "GitHub's rate limit is used up; try again within the hour, or set GITHUB_TOKEN."
            )
        if response.status_code != 200:
            raise SkillSourceError(f"GitHub answered {response.status_code} for {url}")
        return response


def _tree_entry(item: dict) -> Optional[TreeEntry]:
    """A GitHub tree item as a ``TreeEntry``; None for a folder."""
    if item.get("type") == "tree":
        return None
    if item.get("type") == "commit":
        return TreeEntry(item["path"], 0, "submodule")
    if item.get("mode") == "120000":
        return TreeEntry(item["path"], 0, "symlink")
    return TreeEntry(item["path"], int(item.get("size", 0)))


@dataclass
class FakeRepo:
    """A repo of ``InMemorySkillSource``: its branches and its commits'
    files ({path: bytes}), plus any symlinks or submodules."""

    branches: Dict[str, str]
    commits: Dict[str, Dict[str, bytes]]
    default_branch: str = "main"
    others: Dict[str, List[TreeEntry]] = field(default_factory=dict)


class InMemorySkillSource:
    """Fake for tests. ``add_repo`` stores a repo with one commit on
    ``main``; ``push`` adds a commit to a branch. ``calls`` records every
    operation; ``fail_with`` makes every call raise that error."""

    def __init__(self) -> None:
        self.repos: Dict[Tuple[str, str], FakeRepo] = {}
        self.calls: List[tuple] = []
        self.fail_with: Optional[Exception] = None

    def add_repo(
        self, owner: str, repo: str, files: Dict[str, str | bytes], sha: str = "a" * 40, branch: str = "main"
    ) -> str:
        self.repos[(owner, repo)] = FakeRepo(branches={}, commits={}, default_branch=branch)
        return self.push(owner, repo, files, sha, branch)

    def push(self, owner: str, repo: str, files: Dict[str, str | bytes], sha: str, branch: str = "main") -> str:
        fake = self.repos[(owner, repo)]
        fake.commits[sha] = {
            path: content.encode("utf-8") if isinstance(content, str) else content for path, content in files.items()
        }
        fake.branches[branch] = sha
        return sha

    def resolve_commit(self, owner: str, repo: str, ref: Optional[str]) -> str:
        self._called("resolve_commit", owner, repo, ref)
        fake = self._repo(owner, repo)
        ref = fake.default_branch if ref is None else ref
        if ref in fake.branches:
            return fake.branches[ref]
        if ref in fake.commits:
            return ref
        raise SkillSourceNotFound(f"{owner}/{repo}@{ref}")

    def list_files(self, owner: str, repo: str, commit_sha: str) -> List[TreeEntry]:
        self._called("list_files", owner, repo, commit_sha)
        files = self._commit(owner, repo, commit_sha)
        listed = [TreeEntry(path, len(content)) for path, content in files.items()]
        return listed + self._repo(owner, repo).others.get(commit_sha, [])

    def read_file(self, owner: str, repo: str, commit_sha: str, path: str) -> bytes:
        self._called("read_file", owner, repo, commit_sha, path)
        files = self._commit(owner, repo, commit_sha)
        if path not in files:
            raise SkillSourceNotFound(path)
        return files[path]

    def _called(self, *call) -> None:
        self.calls.append(call)
        if self.fail_with is not None:
            raise self.fail_with

    def _repo(self, owner: str, repo: str) -> FakeRepo:
        if (owner, repo) not in self.repos:
            raise SkillSourceNotFound(f"{owner}/{repo}")
        return self.repos[(owner, repo)]

    def _commit(self, owner: str, repo: str, commit_sha: str) -> Dict[str, bytes]:
        fake = self._repo(owner, repo)
        if commit_sha not in fake.commits:
            raise SkillSourceNotFound(f"{owner}/{repo}@{commit_sha}")
        return fake.commits[commit_sha]


@lru_cache(maxsize=1)
def get_skill_source() -> SkillSource:
    """FastAPI dependency: GitHub, with ``GITHUB_TOKEN`` if it is set."""
    return GitHubSkillSource(token=os.getenv("GITHUB_TOKEN") or None)
