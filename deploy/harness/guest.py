"""Entrypoint inside a pinned, unprivileged guest. Never import or run a package."""

import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
from pathlib import Path


class Relay(socketserver.BaseRequestHandler):
    """Connect the native CLI's loopback HTTP client to its single-job socket."""

    def handle(self):
        with socket.socket(socket.AF_UNIX) as upstream:
            upstream.connect("/job/inference.sock")

            def copy(src, dst):
                try:
                    while block := src.recv(65536):
                        dst.sendall(block)
                except OSError:
                    pass
                finally:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass

            threading.Thread(
                target=copy, args=(self.request, upstream), daemon=True
            ).start()
            copy(upstream, self.request)


def command(kind, model):
    if kind == "claude-code":
        return [
            "claude",
            "-p",
            "--model",
            model,
            "--tools",
            "Read",
            "--allowedTools",
            "Read",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--settings",
            "{}",
            "--output-format",
            "text",
        ]
    if kind == "codex":
        return [
            "codex",
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "-c",
            'model_provider="arena"',
            "-c",
            'model_providers.arena.name="Arena"',
            "-c",
            'model_providers.arena.base_url="http://127.0.0.1:8989/v1"',
            "-c",
            'model_providers.arena.wire_api="responses"',
            "-c",
            "features.shell_tool=false",
            "--model",
            model,
            "--output-last-message",
            "/tmp/answer",
            "-",
        ]
    if kind == "custom":
        return ["/opt/arena/adapter", model]
    raise ValueError("Unknown harness")


def main():
    job = json.load(sys.stdin)
    env = dict(
        PATH=os.environ["PATH"],
        HOME="/tmp",
        CODEX_HOME="/tmp/codex",
        ANTHROPIC_BASE_URL="http://127.0.0.1:8989",
        ANTHROPIC_AUTH_TOKEN="local",
        OPENAI_BASE_URL="http://127.0.0.1:8989/v1",
        DISABLE_TELEMETRY="1",
        DISABLE_AUTOUPDATER="1",
    )
    with socketserver.ThreadingTCPServer(("127.0.0.1", 8989), Relay) as relay:
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        result = subprocess.run(
            command(job["kind"], job["model_id"]),
            cwd="/job/package",
            env=env,
            input=job["prompt"],
            text=True,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=85,
        )
        answer = (
            Path("/tmp/answer").read_text() if job["kind"] == "codex" else result.stdout
        )
        if len(answer) > 200000:
            raise ValueError("Guest response too large")
        print(answer.strip(), end="")


if __name__ == "__main__":
    main()
