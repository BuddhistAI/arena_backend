"""Resync: an admin asks for a Resync, which rebuilds a Challenge's repo from
the arena's data. Tests drain the worker synchronously."""

from challenge_setup import admin_read, category, create_challenge  # noqa: F401


def created(response):
    assert response.status_code == 201, response.text
    return response.json()


def listed_ids(client):
    response = client.get("/challenges/list")
    assert response.status_code == 200, response.text
    return [c["id"] for c in response.json()]


def resync(client, challenge, headers):
    return client.post(f"/challenges/resync/{challenge['id']}", headers=headers)


read = admin_read


def test_a_failed_sync_is_published_after_a_resync(
    client, admin_headers, category, repo_host, sync_worker
):
    challenge = created(create_challenge(client, admin_headers, category, title="Tibetan OCR"))
    repo_host.fail_next(5, "Bad credentials")
    sync_worker.drain()
    assert read(client, challenge)["sync_status"] == "failed"

    response = resync(client, challenge, admin_headers)
    assert response.status_code == 200, response.text
    assert (response.json()["sync_status"], response.json()["sync_attempts"]) == ("pending", 0)
    sync_worker.drain()

    synced = read(client, challenge)
    assert synced["sync_status"] == "synced"
    assert synced["last_sync_error"] is None
    assert "challenge.json" in repo_host.repos["challenge-tibetan-ocr"].files


def test_a_non_admin_cannot_resync_a_challenge(
    client, admin_headers, user_headers, category, repo_host, sync_worker
):
    challenge = created(create_challenge(client, admin_headers, category, title="Tibetan OCR"))
    repo_host.fail_next(5)
    sync_worker.drain()

    assert resync(client, challenge, user_headers).status_code == 403
    assert read(client, challenge)["sync_status"] == "failed"


def admin_list(client, headers):
    return client.get("/challenges/admin/list", headers=headers)


def test_only_admins_see_the_admin_view_of_challenges(client, admin_headers, user_headers, category):
    challenge = created(create_challenge(client, admin_headers, category, title="Tibetan OCR"))

    assert admin_list(client, user_headers).status_code == 403
    assert client.get(f"/challenges/admin/{challenge['id']}", headers=user_headers).status_code == 403
    assert client.get("/challenges/admin/list").status_code in (401, 403)


def test_a_resync_rebuilds_the_repo_and_drops_files_added_on_github(
    client, admin_headers, category, repo_host, sync_worker
):
    challenge = created(create_challenge(client, admin_headers, category, title="Tibetan OCR"))
    sync_worker.drain()
    repo = repo_host.repos["challenge-tibetan-ocr"]
    published = dict(repo.files)
    # Someone edits the repo by hand on GitHub.
    repo.files["notes/stray.txt"] = b"added by hand\n"
    repo.files["README.md"] = b"# Edited on GitHub\n"

    resync(client, challenge, admin_headers)
    sync_worker.drain()

    assert repo.files == published


