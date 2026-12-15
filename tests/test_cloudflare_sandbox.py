"""The sandbox port's Cloudflare adapter against a stand-in for the Arena
script runner's HTTP API (tests never call the runner): what it sends, what
it reads back, and how failures surface."""

import base64

import pytest
import requests

from ports.sandbox import CloudflareSandbox, SandboxError, SandboxNotConfigured, ScriptRun

URL = "https://runner.test/run"
TOKEN = "runner-token-for-tests"
ANSWER = {"stdout": "OK\n", "stderr": "", "exit_code": 0, "timed_out": False, "truncated": False, "seconds": 1.2}


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class FakeRunner:
    """Stands in for ``requests.Session``."""

    def __init__(self, response):
        self.response = response
        self.posts = []

    def post(self, url, **options):
        self.posts.append((url, options))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def run(response, files=None, script="scripts/check.py", input_text="བཀྲ་ཤིས།"):
    runner = FakeRunner(response)
    sandbox = CloudflareSandbox(url=URL, token=TOKEN, session=runner)
    return sandbox.run(files or {script: b"print('OK')"}, script, input_text), runner


def test_a_run_sends_the_files_the_script_and_the_input_with_the_token():
    result, runner = run(
        FakeResponse(200, ANSWER), files={"SKILL.md": "བོད།".encode(), "scripts/check.py": b"\x00\xff"}
    )

    assert result == ScriptRun(stdout="OK\n", stderr="", exit_code=0, seconds=1.2)
    [(url, options)] = runner.posts
    assert url == URL
    assert options["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    assert options["allow_redirects"] is False
    assert options["json"] == {
        "files": {
            "SKILL.md": base64.b64encode("བོད།".encode()).decode(),
            "scripts/check.py": base64.b64encode(b"\x00\xff").decode(),
        },
        "script": "scripts/check.py",
        "input": "བཀྲ་ཤིས།",
    }


def test_a_script_that_fails_is_a_run_not_an_error():
    result, _ = run(FakeResponse(200, {**ANSWER, "stderr": "boom", "exit_code": 124, "timed_out": True}))

    assert (result.exit_code, result.stderr, result.timed_out) == (124, "boom", True)


def test_output_cut_in_the_middle_of_a_character_can_still_be_stored_and_sent():
    result, _ = run(FakeResponse(200, {**ANSWER, "stdout": "ok\ud83d", "truncated": True}))

    assert result.stdout == "ok?"
    assert result.truncated


@pytest.mark.parametrize(
    "response, message",
    [
        (FakeResponse(401, {"detail": "Missing or wrong token."}), "answered 401: Missing or wrong token."),
        (FakeResponse(502, ValueError("not JSON")), "answered 502"),
        (FakeResponse(302, None), "answered 302"),
        (FakeResponse(200, ValueError("not JSON")), "not a script run"),
        (FakeResponse(200, {"stdout": "OK"}), "not a script run"),
        (FakeResponse(200, {**ANSWER, "exit_code": True}), "not a script run"),
        (requests.Timeout("slow"), "did not answer within 60 seconds"),
        (requests.ConnectionError(f"refused, sent {TOKEN}"), r"could not be reached \(ConnectionError\)"),
    ],
)
def test_a_runner_that_cannot_run_the_script_is_an_error_without_the_token(response, message):
    with pytest.raises(SandboxError, match=message) as caught:
        run(response)

    assert TOKEN not in str(caught.value)


def test_it_is_configured_from_the_environment_and_never_shows_the_token():
    sandbox = CloudflareSandbox.from_env({"CLOUDFLARE_RUNNER_URL": f" {URL} ", "CLOUDFLARE_RUNNER_TOKEN": TOKEN})

    assert sandbox.url == URL
    assert TOKEN not in repr(sandbox)


@pytest.mark.parametrize(
    "environ, named",
    [
        ({}, "CLOUDFLARE_RUNNER_URL and CLOUDFLARE_RUNNER_TOKEN"),
        ({"CLOUDFLARE_RUNNER_URL": URL, "CLOUDFLARE_RUNNER_TOKEN": " "}, "CLOUDFLARE_RUNNER_TOKEN"),
        ({"CLOUDFLARE_RUNNER_URL": "http://runner.test/run", "CLOUDFLARE_RUNNER_TOKEN": TOKEN}, "https://"),
    ],
)
def test_a_missing_variable_or_a_url_that_is_not_https_is_not_configured(environ, named):
    with pytest.raises(SandboxNotConfigured, match=named):
        CloudflareSandbox.from_env(environ)


def test_a_runner_on_this_machine_may_use_http():
    environ = {"CLOUDFLARE_RUNNER_URL": "http://localhost:8787/run", "CLOUDFLARE_RUNNER_TOKEN": TOKEN}

    assert CloudflareSandbox.from_env(environ).url == "http://localhost:8787/run"
