import io
import zipfile
import importlib.util
from pathlib import Path
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from test_battle_start import read_battle, start_battle  # noqa: F401
from test_battle_vote import vote, ratings  # noqa: F401
from test_platform import draft, publish, provider, MODELS  # noqa: F401


def upload(client, headers, shared=False, **files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, value in {
            "SKILL.md": "Translate using glossary",
            "memory.md": "Prior terms",
            "glossary.csv": "dharma,teaching",
            **files,
        }.items():
            archive.writestr(name, value)
    return client.post(
        "/platform/packages",
        headers=headers,
        files={"file": ("test.zip", buf.getvalue())},
        data={"name": "Translator", "share_consent": shared},
    )


def card(pkg=None, model=MODELS[0]):
    return dict(
        name="Translator" if pkg else "Baseline", model_id=model, package_id=pkg
    )


def test_same_model_vote(
    client, provider, user_headers, battle_worker, db, admin_headers
):
    pkg = upload(client, user_headers).json()
    other = upload(client, user_headers, **{"memory.md": "Alternate"})
    assert pkg["digest"] != other.json()["digest"]
    path = f"/platform/packages/{pkg['id']}/download"
    assert client.get(path, headers=admin_headers).status_code == 404
    assert client.get(path, headers=user_headers).status_code == 200
    row = draft(
        client,
        user_headers,
        methods=["human"],
        configurations=[card(), card(pkg["id"])],
    )
    live = publish(client, user_headers, row)
    arena = live["arena_id"]
    started = start_battle(client, user_headers, arena)
    assert started.status_code == 202, started.text
    battle_worker.drain()
    bid = started.json()["id"]
    ready = read_battle(client, user_headers, bid)
    assert ready["status"] == "ready" and ready["model_a"] is ready["model_b"] is None
    assert {c.model_id for c in provider.calls} == {MODELS[0]}
    assert (
        sum("Prior terms" in c.user and "dharma" in c.user for c in provider.calls) == 1
    )
    assert all(
        "RuntimeError" not in c.user and "Prior terms" not in c.system
        for c in provider.calls
    )
    reveal = vote(client, user_headers, bid, "a").json()
    assert {
        reveal[k]["configuration"]["package_hash"] for k in ("model_a", "model_b")
    } == {None, pkg["digest"]}
    scores = ratings(db, arena)
    assert len(scores) == 2 and len(set(scores.values())) == 2
    url = f"/platform/evaluations/{row['id']}"
    rows = client.get(url + "/leaderboard").json()["rows"]
    assert {r["configuration_id"] for r in rows} == set(scores)
    assert all(r["avg_latency_ms"] >= 0 and r["avg_tokens"] > 0 for r in rows)
    assert (
        client.patch(
            url, headers=user_headers, json={"configurations": None}
        ).status_code
        == 409
    )


def test_pinned_reuse(client, user_headers, admin_headers, provider, skill_source):
    sha = skill_source.add_repo("org", "translator", {"SKILL.md": "First"})
    pkg = client.post(
        "/platform/packages",
        headers=user_headers,
        data={
            "github": "https://github.com/org/translator",
            "name": "First",
            "share_consent": True,
        },
    ).json()
    skill_source.push("org", "translator", {"SKILL.md": "Changed"}, "b" * 40)
    assert pkg["provenance"]["commit_sha"] == sha
    data = client.get(
        f"/platform/packages/{pkg['id']}/download", headers=admin_headers
    ).content
    assert zipfile.ZipFile(io.BytesIO(data)).read("SKILL.md") == b"First"
    second = upload(client, admin_headers).json()
    cards = [card(), card(pkg["id"]), card(second["id"]), card(pkg["id"], MODELS[1])]
    live = publish(
        client,
        admin_headers,
        draft(client, admin_headers, methods=["human"], configurations=cards),
    )
    assert len(live["configurations"]) == 4


@pytest.mark.parametrize(
    "files",
    [{"../unsafe.txt": "x"}, {"notes.txt": "api_key=123456789"}, {"data.bin": b"\0"}],
)
def test_bad_upload(client, user_headers, files):
    assert upload(client, user_headers, **files).status_code in (400, 422)


def test_invalid_modes(client, user_headers):
    row = draft(client, user_headers, methods=["human"])
    for extra in ({"harness": "shell"}, {"name": "Other name"}):
        response = client.patch(
            f"/platform/evaluations/{row['id']}",
            headers=user_headers,
            json={"configurations": [card(), {**card(), **extra}]},
        )
        assert response.status_code == 422


def test_backfill_retains_removed_ratings_and_skill_history():
    path = next(Path("alembic/versions").glob("eb02*.py"))
    spec = importlib.util.spec_from_file_location("upgrade", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with sa.create_engine("sqlite://").begin() as conn:
        for stmt in [
            "CREATE TABLE platform_evaluation(id TEXT)",
            "CREATE TABLE arena_challenge(id TEXT, skill_source JSON)",
            "CREATE TABLE arena_model_pool(arena_challenge_id TEXT,arena_model_id TEXT)",
            "CREATE TABLE arena_rating(arena_challenge_id TEXT,arena_model_id TEXT,rating FLOAT,vote_count INT)",
            "CREATE TABLE battle(arena_challenge_id TEXT,model_a TEXT,model_b TEXT)",
            """INSERT INTO arena_challenge VALUES ('a',NULL),('b','{}')""",
            "INSERT INTO arena_rating VALUES ('a','retired',1100,12)",
            "INSERT INTO battle VALUES ('b','one','two')",
        ]:
            conn.exec_driver_sql(stmt)
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        module.upgrade()  # Re-adopt existing tables without duplicating participants.
        assert conn.exec_driver_sql(
            "SELECT rating,vote_count FROM arena_rating"
        ).one() == (1100, 12)
        assert conn.exec_driver_sql(
            "SELECT id,harness FROM arena_configuration ORDER BY id"
        ).all() == [
            ("one", "legacy-skill"),
            ("retired", "legacy-baseline"),
            ("two", "legacy-skill"),
        ]


@pytest.mark.parametrize("kind", ["codex", "claude-code", "custom"])
def test_native_job_policy(kind, monkeypatch):
    import json
    import threading
    from service import native_harness
    from ports.model_gateway import GENERATION_SETTINGS, ModelGatewayError

    digest = "sha256:" + "a" * 64
    monkeypatch.setenv("ARENA_HARNESS_IMAGES", json.dumps({kind: digest}))
    monkeypatch.setenv("ARENA_HARNESS_TOKEN", "broker-only")
    monkeypatch.setenv("ARENA_HARNESS_URL", "https://runner.example/jobs")
    info = dict(harness=kind + "@" + digest, model_id=MODELS[0])

    def post(url, **kwargs):
        job = kwargs["json"]
        assert "broker-only" not in str(job)
        assert job["isolation"]["network"] == "none" and job["isolation"]["tools"] == [
            "read"
        ]
        assert not kwargs["allow_redirects"]
        response = native_harness.requests.Response()
        response.status_code = 200
        response._content_consumed = True
        response._content = json.dumps(
            dict(
                **info,
                output="A",
                prompt_tokens=1,
                completion_tokens=1,
                cost_usd="0.01",
                provider=kind,
                served_model=MODELS[0],
            )
        ).encode()
        return response

    monkeypatch.setattr(native_harness.requests, "post", post)
    args = (
        info,
        {"SKILL.md": b"instructions"},
        "task",
        "input",
        GENERATION_SETTINGS,
        threading.Event(),
    )
    assert native_harness.run(*args).output == "A"
    monkeypatch.delenv("ARENA_HARNESS_TOKEN")
    with pytest.raises(ModelGatewayError):
        native_harness.run(*args)


def test_runner_command_has_no_host_keys_or_egress():
    from deploy.harness.guest import command
    from deploy.harness.runner import docker_command

    args = docker_command("job", "/tmp/job", "example@sha256:" + "a" * 64)
    for flag in (
        "--network=none",
        "--cap-drop=ALL",
        "--read-only",
        "--cpus=1",
        "--memory=1g",
        "--pids-limit=64",
        "--user=65532:65532",
    ):
        assert flag in args
    assert "--env" not in args
    assert command("claude-code", MODELS[0])[0] == "claude"
    assert command("codex", MODELS[0])[:2] == ["codex", "exec"]
    assert command("custom", MODELS[0])[0] == "/opt/arena/adapter"
    with pytest.raises(ValueError):
        command("shell", MODELS[0])


def test_runner_metering_and_cleanup(monkeypatch):
    import base64
    import json
    import socket
    import subprocess
    from deploy.harness import runner

    digest = "sha256:" + "a" * 64
    monkeypatch.setenv("ARENA_RUNNER_IMAGES", json.dumps({"custom": "test@" + digest}))
    monkeypatch.setenv("OPENROUTER_API_KEY", "broker-only")
    calls = []

    def provider_call(url, **kwargs):
        assert url == "https://openrouter.ai/api/v1/chat/completions"
        assert kwargs["json"]["model"] == MODELS[0]
        assert kwargs["json"]["max_tokens"] == 256
        response = runner.requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content_consumed = True
        response._content = b'{"model":"snapshot","usage":{"prompt_tokens":12,"completion_tokens":3,"cost":"0.003"}}'
        return response

    def docker(args, **kwargs):
        assert "broker-only" not in str((args, kwargs))
        folder = Path(args[args.index("--mount") + 1].split("source=")[1].split(",")[0])
        calls.append(folder)
        assert (folder / "package/SKILL.md").read_text() == "Translate"
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(folder / "inference.sock"))
            body = b'{"model":"wrong-model","max_tokens":2000,"messages":[]}'
            conn.sendall(
                b"POST /v1/chat/completions HTTP/1.0\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )
            result = conn.makefile("rb").read()
            assert b"200 OK" in result and b"snapshot" in result
        return subprocess.CompletedProcess(args, 0, "Answer")

    monkeypatch.setattr(runner.requests, "post", provider_call)
    monkeypatch.setattr(runner.subprocess, "run", docker)
    result = runner.run(
        dict(
            harness="custom@" + digest,
            model_id=MODELS[0],
            system="task",
            input="sample",
            parameters={"temperature": 0, "max_tokens": 256},
            files={"SKILL.md": base64.b64encode(b"Translate").decode()},
        )
    )
    assert result["cost_usd"] == "0.003" and result["completion_tokens"] == 3
    assert not calls[0].exists()

def test_direct_api_rejects_executable_package(client, user_headers, db):
    from service.configurations import validate_cards
    from models import User
    from schemas.platform import HumanConfiguration
    from fastapi import HTTPException
    pkg = upload(client, user_headers, **{"scripts/test.py": "raise RuntimeError"}).json()
    user = db.get(User, user_headers["Authorization"].split(" ")[1])
    with pytest.raises(HTTPException, match="cannot execute scripts"):
        validate_cards(db, [HumanConfiguration(**card(pkg["id"])).model_dump()], user)


def test_alternate_instruction_file(client, user_headers):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("translator/CLAUDE.md", "Translate carefully.")
        archive.writestr("translator/memory.md", "Remember terminology.")
    response = client.post("/platform/packages", headers=user_headers,
        files={"file": ("translator.zip", data.getvalue())}, data={"name": "Translator"})
    assert response.status_code == 201, response.text
    assert {item["path"] for item in response.json()["manifest"]} == {"SKILL.md", "memory.md"}
    assert upload(client, user_headers, **{"private.md":"reader@example.org"}).status_code == 422


def test_delete_unused_version(client, user_headers, admin_headers, storage):
    first = upload(client, user_headers, shared=True).json()
    second = upload(client, user_headers, **{"memory.md": "Alternate"}).json()
    path = f"/platform/packages/{first['id']}"
    stored = {key for key in storage.objects if first["id"] in key}
    assert len(stored) == 1

    assert client.delete(path).status_code in (401, 403)
    # Shared, so an admin sees it, but only its owner may delete it.
    [seen] = client.get("/platform/packages", headers=admin_headers).json()
    assert first["owned"] is True and seen["owned"] is False
    assert client.delete(path, headers=admin_headers).status_code == 403
    private = f"/platform/packages/{second['id']}"
    assert client.delete(private, headers=admin_headers).status_code == 404

    assert client.delete(path, headers=user_headers).status_code == 204
    assert not stored & set(storage.objects)
    assert [p["id"] for p in client.get("/platform/packages", headers=user_headers).json()] == [second["id"]]
    assert client.get(private + "/download", headers=user_headers).status_code == 200
    assert client.delete(path, headers=user_headers).status_code == 404


def test_used_version_cannot_be_deleted(client, provider, user_headers, admin_headers):
    pkg = upload(client, user_headers, shared=True).json()
    path = f"/platform/packages/{pkg['id']}"
    cards = [card(), card(pkg["id"])]
    row = draft(client, user_headers, name="Verse test", methods=["human"], configurations=cards)

    refused = client.delete(path, headers=user_headers)
    assert refused.status_code == 409 and "Your draft “Verse test”" in refused.json()["detail"]
    url = f"/platform/evaluations/{row['id']}"
    other = [card(), card(model=MODELS[1])]
    assert client.patch(url, headers=user_headers, json={"configurations": other}).status_code == 200

    # Another user's evaluation blocks it too, without revealing its name.
    theirs = draft(client, admin_headers, name="Secret study", methods=["human"], configurations=cards)
    refused = client.delete(path, headers=user_headers)
    assert refused.status_code == 409 and "Secret study" not in refused.text
    client.patch(f"/platform/evaluations/{theirs['id']}", headers=admin_headers, json={"configurations": other})

    assert client.patch(url, headers=user_headers, json={"configurations": cards}).status_code == 200
    publish(client, user_headers, row)
    refused = client.delete(path, headers=user_headers)
    assert refused.status_code == 409 and "for its results" in refused.json()["detail"]
    assert client.get(path + "/download", headers=user_headers).status_code == 200


def test_delete_succeeds_when_file_removal_fails(client, user_headers, storage, monkeypatch):
    pkg = upload(client, user_headers).json()

    def fail(key):
        raise RuntimeError("storage is down")

    monkeypatch.setattr(storage, "delete", fail)
    assert client.delete(f"/platform/packages/{pkg['id']}", headers=user_headers).status_code == 204
    assert client.get("/platform/packages", headers=user_headers).json() == []


def skill_zip(**files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, value in {"SKILL.md": "Translate using glossary", **files}.items():
            archive.writestr(name, value)
    return buf.getvalue()


def upload_official(client, headers, *names, shared=True, bad=()):
    files = [("files", (f"{name}.zip", b"not a zip" if name in bad else skill_zip(**{"memory.md": name})))
             for name in names]
    return client.post("/platform/admin/packages", headers=headers, files=files,
                       data={"names": list(names), "shared": str(shared).lower()})


def test_admins_upload_several_official_skills_and_one_bad_file_does_not_stop_the_rest(
        client, admin_headers, user_headers):
    response = upload_official(client, admin_headers, "glossary", "broken", "commentary", bad={"broken"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["name"] for item in body["created"]] == ["glossary", "commentary"]
    assert all(item["official"] and item["shared"] for item in body["created"])
    assert [item["name"] for item in body["failed"]] == ["broken"]
    assert body["failed"][0]["error"]

    listed = client.get("/platform/packages", headers=user_headers).json()
    assert {item["name"] for item in listed} == {"glossary", "commentary"}
    assert all(item["official"] and not item["owned"] and item["owner"].startswith("admin") for item in listed)


def test_only_admins_manage_official_skills(client, admin_headers, user_headers):
    assert upload_official(client, user_headers, "glossary").status_code == 403
    assert client.get("/platform/admin/packages", headers=user_headers).status_code == 403
    assert client.get("/platform/admin/packages").status_code == 401
    [pkg] = upload_official(client, admin_headers, "glossary").json()["created"]
    path = f"/platform/admin/packages/{pkg['id']}"
    assert client.patch(path, headers=user_headers, json={"shared": False}).status_code == 403


def test_admins_hide_an_official_skill_from_users_and_show_it_again(
        client, admin_headers, user_headers, make_user, headers_for):
    [pkg] = upload_official(client, admin_headers, "glossary", shared=False).json()["created"]
    path = f"/platform/admin/packages/{pkg['id']}"
    other_admin = headers_for(make_user("admin"))

    # Hidden: every admin still sees it, users do not.
    assert client.get("/platform/packages", headers=user_headers).json() == []
    assert client.get(f"/platform/packages/{pkg['id']}/download", headers=user_headers).status_code == 404
    assert [p["id"] for p in client.get("/platform/packages", headers=other_admin).json()] == [pkg["id"]]
    [row] = client.get("/platform/admin/packages", headers=other_admin).json()
    assert row["shared"] is False and row["used_in"] == 0

    shown = client.patch(path, headers=other_admin, json={"shared": True})
    assert shown.status_code == 200 and shown.json()["shared"] is True
    assert [p["id"] for p in client.get("/platform/packages", headers=user_headers).json()] == [pkg["id"]]
    assert client.patch(path, headers=admin_headers, json={"shared": False}).json()["shared"] is False
    assert client.get("/platform/packages", headers=user_headers).json() == []


def test_a_users_shared_skill_cannot_be_switched_as_official(client, admin_headers, user_headers):
    pkg = upload(client, user_headers, shared=True).json()
    assert pkg["official"] is False
    response = client.patch(f"/platform/admin/packages/{pkg['id']}", headers=admin_headers, json={"shared": False})
    assert response.status_code == 404
    assert client.get("/platform/admin/packages", headers=admin_headers).json() == []


def test_official_skill_usage_is_counted(client, provider, admin_headers, user_headers):
    [pkg] = upload_official(client, admin_headers, "glossary").json()["created"]
    draft(client, user_headers, name="Verse test", methods=["human"], configurations=[card(), card(pkg["id"])])
    [row] = client.get("/platform/admin/packages", headers=admin_headers).json()
    assert row["used_in"] == 1
