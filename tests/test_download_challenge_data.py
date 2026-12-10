"""Challenge data downloads: anyone, signed in or not, downloads a Challenge's
Inputs and Media Archive from our storage, named after its repo. The Ground
Truth is never downloadable."""

from test_create_challenge import (  # noqa: F401  (category is a fixture)
    OCR_GROUND_TRUTH,
    OCR_INPUTS,
    category,
    create_challenge,
    zip_of,
)
from test_download_submission import served


def download(client, path):
    """The download's redirect target, followed by hand: anonymous, no sign-in."""
    response = client.get(path, follow_redirects=False)
    assert response.status_code in (302, 307), response.text
    return response.headers["location"]


def create_ocr_challenge(client, admin_headers, category, archive):
    response = create_challenge(
        client,
        admin_headers,
        category,
        inputs=OCR_INPUTS,
        ground_truth=OCR_GROUND_TRUTH,
        media_archive=archive,
    )
    assert response.status_code == 201, response.text
    return response.json()


def public_view(client, challenge_id):
    response = client.get(f"/challenges/{challenge_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_visitor_downloads_the_media_archive_named_after_the_repo(client, admin_headers, category, storage):
    archive = zip_of("images/p1.png", "images/p2.png")
    created = create_ocr_challenge(client, admin_headers, category, archive)

    view = public_view(client, created["id"])
    content, file_name = served(storage, download(client, view["media_download_url"]))

    assert content == archive
    assert file_name == f"{created['repo_name']}-media.zip"


def test_a_visitor_downloads_the_inputs_named_after_the_repo(client, admin_headers, category, storage):
    created = create_ocr_challenge(client, admin_headers, category, zip_of("images/p1.png", "images/p2.png"))

    view = public_view(client, created["id"])
    content, file_name = served(storage, download(client, view["inputs_download_url"]))

    assert content == OCR_INPUTS
    assert file_name == f"{created['repo_name']}-inputs.jsonl"


def test_the_public_view_and_list_give_download_paths_but_never_storage_keys(client, admin_headers, category):
    created = create_ocr_challenge(client, admin_headers, category, zip_of("images/p1.png", "images/p2.png"))

    [listed] = client.get("/challenges/list").json()
    for view in (public_view(client, created["id"]), listed):
        assert view["media_download_url"] == f"/challenges/{created['id']}/download/media"
        assert view["inputs_download_url"] == f"/challenges/{created['id']}/download/inputs"
        assert not {"inputs_key", "media_archive_key", "ground_truth_key"} & view.keys()


def test_a_challenge_without_media_has_no_media_download(client, admin_headers, category, storage):
    created = create_challenge(client, admin_headers, category).json()

    assert public_view(client, created["id"])["media_download_url"] is None
    response = client.get(f"/challenges/{created['id']}/download/media", follow_redirects=False)
    assert response.status_code == 404
    assert storage.presigned_downloads == []


def test_the_ground_truth_is_not_downloadable(client, admin_headers, category, storage):
    created = create_challenge(client, admin_headers, category).json()

    response = client.get(f"/challenges/{created['id']}/download/ground_truth", follow_redirects=False)

    assert response.status_code == 422
    assert storage.presigned_downloads == []


def test_a_deleted_challenge_has_no_downloads(client, admin_headers, category, storage):
    created = create_ocr_challenge(client, admin_headers, category, zip_of("images/p1.png", "images/p2.png"))
    assert client.delete(f"/challenges/remove/{created['id']}", headers=admin_headers).status_code < 300

    response = client.get(f"/challenges/{created['id']}/download/media", follow_redirects=False)

    assert response.status_code == 404
    assert storage.presigned_downloads == []
