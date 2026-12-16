"""Sandbox port: run one script of a skill, away from this server.

``run(files, script, input_text)`` puts ``files`` in a new, empty sandbox,
runs ``script`` (one of them) there with ``input_text`` on stdin, and gives
back what it printed as a ``ScriptRun``. A script that crashes or runs too
long is still a ``ScriptRun``; only a sandbox that could not run it at all is
a ``SandboxError``.

In production ``get_sandbox`` returns ``CloudflareSandbox``: the Arena script
runner (https://github.com/BuddhistAI/arena-script-runner), a Cloudflare
Worker that starts a fresh container without internet or secrets for every
run. It is configured from ``CLOUDFLARE_RUNNER_URL`` and
``CLOUDFLARE_RUNNER_TOKEN``; without them it raises ``SandboxNotConfigured``
and everything that runs no scripts keeps working. Scripts are never run on
this server. Tests use ``InMemorySandbox``.
"""

import base64
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Union
from urllib.parse import urlparse

import requests

URL_VARIABLE = "CLOUDFLARE_RUNNER_URL"
TOKEN_VARIABLE = "CLOUDFLARE_RUNNER_TOKEN"

RUNNABLE_EXTENSIONS = (".py", ".sh", ".js")
"""The script types the runner can run (python3, bash and node)."""
MAX_INPUT_CHARACTERS = 200_000
"""The longest stdin the runner accepts."""
RUN_TIMEOUT_SECONDS = 60
"""How long one run may take in all. The runner itself stops a script after
10 seconds; the rest is for starting the container."""

_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class SandboxError(Exception):
    """The sandbox could not run the script (an outage, a refused token, an
    answer that makes no sense, ...). Says nothing about the script."""


class SandboxNotConfigured(SandboxError):
    """There is no sandbox to run scripts in."""


@dataclass(frozen=True)
class ScriptRun:
    """What one run of a script printed, and how it ended.

    Attributes:
        exit_code: 0 when the script succeeded.
        timed_out: Whether it was stopped for running too long.
        truncated: Whether its output was too long and was cut.
        seconds: How long the run took, starting the sandbox included.
    """

    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool = False
    truncated: bool = False
    seconds: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def well_formed(text: str) -> str:
    """``text`` with every lone surrogate replaced. JSON can carry one (the
    runner may cut its output in the middle of a pair), but UTF-8 cannot."""
    return text.encode("utf-8", "replace").decode("utf-8")


def can_run(path: str) -> bool:
    """Whether the sandbox can run a file with this name."""
    return PurePosixPath(path).suffix.lower() in RUNNABLE_EXTENSIONS


class Sandbox(Protocol):
    def run(self, files: Mapping[str, bytes], script: str, input_text: str) -> ScriptRun:
        """Run ``script``, one of ``files`` (by path), with ``input_text`` on
        stdin. Safe to call from several threads at once; never retried.

        Raises:
            SandboxError: The sandbox could not run it.
        """


class CloudflareSandbox:
    def __init__(
        self,
        *,
        url: str,
        token: str,
        session: Optional[requests.Session] = None,
        timeout: float = RUN_TIMEOUT_SECONDS,
    ) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS):
            # The token and the skill's files would travel in the clear.
            raise SandboxNotConfigured(f"{URL_VARIABLE} must be an https:// URL")
        self.url = url
        self._token = token
        self.session = session or requests.Session()
        self.timeout = timeout

    def __repr__(self) -> str:
        # Keeps the token out of logs and tracebacks that print the sandbox.
        return f"CloudflareSandbox(url={self.url!r})"

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None, **options: Any) -> "CloudflareSandbox":
        """Configured from ``environ`` (the process environment by default)."""
        environ = os.environ if environ is None else environ
        values = {name: (environ.get(name) or "").strip() for name in (URL_VARIABLE, TOKEN_VARIABLE)}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise SandboxNotConfigured(f"{' and '.join(missing)} not set")
        return cls(url=values[URL_VARIABLE], token=values[TOKEN_VARIABLE], **options)

    def run(self, files: Mapping[str, bytes], script: str, input_text: str) -> ScriptRun:
        body = {
            "files": {path: base64.b64encode(content).decode("ascii") for path, content in files.items()},
            "script": script,
            "input": input_text,
        }
        try:
            response = self.session.post(
                self.url,
                json=body,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.Timeout:
            raise SandboxError(f"The script runner did not answer within {self.timeout:g} seconds") from None
        except requests.RequestException as exc:
            raise SandboxError(f"The script runner could not be reached ({type(exc).__name__})") from None
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if response.status_code != 200:
            detail = answer.get("detail") if isinstance(answer, dict) else None
            raise SandboxError(
                f"The script runner answered {response.status_code}" + (f": {str(detail)[:500]}" if detail else "")
            )
        return _script_run(answer)


def _script_run(answer: Any) -> ScriptRun:
    """The runner's 200 answer, checked."""
    if (
        not isinstance(answer, dict)
        or not isinstance(answer.get("stdout"), str)
        or not isinstance(answer.get("stderr"), str)
        or type(answer.get("exit_code")) is not int
    ):
        raise SandboxError("The script runner gave an answer that is not a script run")
    seconds = answer.get("seconds")
    return ScriptRun(
        stdout=well_formed(answer["stdout"]),
        stderr=well_formed(answer["stderr"]),
        exit_code=answer["exit_code"],
        timed_out=answer.get("timed_out") is True,
        truncated=answer.get("truncated") is True,
        seconds=float(seconds) if type(seconds) in (int, float) else 0.0,
    )


@dataclass(frozen=True)
class SandboxCall:
    """One ``run`` call, as the fake records it."""

    files: Dict[str, bytes]
    script: str
    input_text: str


class InMemorySandbox:
    """Fake for tests: runs nothing. ``script(path, outcome)`` says how a
    script ends from now on: a ``ScriptRun``, or a ``SandboxError`` to raise.
    Any other script prints its input in upper case. ``calls`` records every
    run. Safe to call from several threads at once."""

    def __init__(self) -> None:
        self.calls: List[SandboxCall] = []
        self._outcomes: Dict[str, Union[ScriptRun, SandboxError]] = {}
        self._lock = threading.Lock()

    def script(self, path: str, outcome: Union[ScriptRun, SandboxError]) -> None:
        self._outcomes[path] = outcome

    def run(self, files: Mapping[str, bytes], script: str, input_text: str) -> ScriptRun:
        with self._lock:
            self.calls.append(SandboxCall(dict(files), script, input_text))
        outcome = self._outcomes.get(script)
        if isinstance(outcome, SandboxError):
            raise outcome
        return outcome or ScriptRun(stdout=input_text.upper(), stderr="", exit_code=0)


def get_sandbox() -> Sandbox:
    """The sandbox port, configured from the environment. Raises
    ``SandboxNotConfigured`` without a script runner."""
    return CloudflareSandbox.from_env()


def sandbox_configured() -> bool:
    """Whether there is a script runner to run scripts in. Does not call it."""
    try:
        CloudflareSandbox.from_env()
    except SandboxNotConfigured:
        return False
    return True


def get_sandbox_lazily() -> Callable[[], Sandbox]:
    """FastAPI dependency for routes that need the sandbox only sometimes:
    it returns ``get_sandbox`` uncalled."""
    return get_sandbox
