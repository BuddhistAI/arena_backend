"""Run isolated local PostgreSQL/Redis on TCP without Docker/system packages.

Install requirements-local.txt in a separate environment, then run this script.
It creates only dedicated arena_dev/arena_test databases and writes their
settings to ignored .local-services/connections.json. It never reads .env or
contacts the application's configured services. Ctrl+C stops owned processes.
"""
from __future__ import annotations

import json
import argparse
import os
from pathlib import Path
import signal
import socket
import subprocess
import threading
import time

import pgserver.postgres_server as pg
import redislite


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", nargs=argparse.REMAINDER, help="Run a command alongside the local services, then stop them")
    args = parser.parse_args()
    state = Path(__file__).resolve().parents[1] / ".local-services"
    state.mkdir(mode=0o700, exist_ok=True)
    os.chmod(state, 0o700)
    pgdata = state / "postgres"
    pg_bin = pg.POSTGRES_BIN_PATH
    pg_env = dict(os.environ)
    pg_env["LD_LIBRARY_PATH"] = str(pg_bin.parent / "lib") + (":" + pg_env["LD_LIBRARY_PATH"] if pg_env.get("LD_LIBRARY_PATH") else "")
    for port in (55432, 6387):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
    if not (pgdata / "PG_VERSION").exists():
        subprocess.run([str(pg_bin / "initdb"), "-D", str(pgdata), "-U", "postgres", "-A", "trust", "--encoding=UTF8", "--no-locale"], env=pg_env, check=True, stdout=subprocess.DEVNULL)
    processes: list[subprocess.Popen] = []
    with (state / "postgres.log").open("a") as pglog, (state / "redis.log").open("a") as redislog:
        try:
            processes.append(subprocess.Popen([str(pg_bin / "postgres"), "-D", str(pgdata), "-h", "127.0.0.1", "-k", "", "-p", "55432"], env=pg_env, stdout=pglog, stderr=pglog))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if processes[0].poll() is not None:
                    raise RuntimeError("Local PostgreSQL stopped; inspect .local-services/postgres.log")
                ready = subprocess.run([str(pg_bin / "pg_isready"), "-h", "127.0.0.1", "-p", "55432", "-U", "postgres"], env=pg_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
                if ready == 0:
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("Local PostgreSQL did not become ready in 30 seconds")
            psql = [str(pg_bin / "psql"), "-h", "127.0.0.1", "-p", "55432", "-U", "postgres", "-d", "postgres", "-Atc"]
            for name in ("arena_dev", "arena_test"):
                found = subprocess.check_output(psql + [f"SELECT datname FROM pg_database WHERE datname = '{name}'"], env=pg_env, text=True).strip()
                if not found:
                    subprocess.run(psql + [f'CREATE DATABASE "{name}"'], env=pg_env, check=True, stdout=subprocess.DEVNULL)
            processes.append(subprocess.Popen([redislite.__redis_executable__, "--bind", "127.0.0.1", "--port", "6387", "--save", "", "--appendonly", "no", "--protected-mode", "yes", "--dir", str(state)], stdout=redislog, stderr=redislog))
            import redis
            client = redis.Redis(host="127.0.0.1", port=6387, socket_connect_timeout=1)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    if client.ping():
                        break
                except redis.ConnectionError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("Local Redis did not become ready; inspect .local-services/redis.log")
            settings = {
                "DATABASE_URL": "postgresql://postgres@127.0.0.1:55432/arena_dev",
                "TEST_DATABASE_URL": "postgresql://postgres@127.0.0.1:55432/arena_test",
                "REDIS_URL": "redis://127.0.0.1:6387/0",
                "ENABLE_BACKGROUND_WORKERS": "false",
                "AUTO_CREATE_SCHEMA": "false",
            }
            output = state / "connections.json"
            output.write_text(json.dumps(settings, indent=2) + "\n")
            os.chmod(output, 0o600)
            print("Local PostgreSQL :55432 and Redis :6387 ready. Settings: .local-services/connections.json", flush=True)
            if args.run:
                child_env = {**os.environ, **settings}
                raise SystemExit(subprocess.run(args.run, env=child_env).returncode)
            stopped = threading.Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stopped.set())
            stopped.wait()
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()


if __name__ == "__main__":
    main()
