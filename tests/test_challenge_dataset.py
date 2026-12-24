"""Challenge Dataset: anyone, signed in or not, downloads one zip with
everything needed to run inference and submit, whatever the task: the
Inputs, the sample Predictions File, a README and, when the Challenge has
them, its media files at the paths the Inputs name. Never the Ground Truth."""

import io
import json
import zipfile
import pytest
from challenge_setup import OCR_GROUND_TRUTH, OCR_INPUTS, admin_read, category, create_challenge, jsonl, zip_of  # noqa: F401
from test_download_submission import served  # noqa: F401
from challenge_setup import set_columns  # noqa: F401

MCQ_INPUTS = jsonl(
    {"id": "q1", "input": {"question": "Who wrote the Bodhicaryavatara?", "choices": ["Shantideva", "Nagarjuna"]}},
    {"id": "q2", "input": {"question": "How many chapters does it have?", "choices": ["Ten", "Twelve"]}},
)
MCQ_GROUND_TRUTH = jsonl({"id": "q1", "reference": "Shantideva"}, {"id": "q2", "reference": "Ten"})
DATASET_FILES = {"inputs.jsonl", "sample_submission.jsonl", "README.md"}


def created(response):
    assert response.status_code == 201, response.text
    return response.json()


def download(client, challenge_id):
    """The Dataset as a participant gets it: the redirect from the public
    view's ``dataset_download_url``, anonymous, followed by hand."""
    path = public_view(client, challenge_id)["dataset_download_url"]
    response = client.get(path, follow_redirects=False)
    assert response.status_code in (302, 307), response.text
    return response.headers["location"]


def unzipped(content):
    with zipfile.ZipFile(io.BytesIO(content)) as dataset:
        return {name: dataset.read(name) for name in dataset.namelist()}


def public_view(client, challenge_id):
    response = client.get(f"/challenges/{challenge_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_challenge_without_media_downloads_its_inputs_sample_submission_and_readme(
    client, admin_headers, category, storage
):
    challenge = created(create_challenge(
        client, admin_headers, category, scorer_name="mcq_accuracy",
        inputs=MCQ_INPUTS, ground_truth=MCQ_GROUND_TRUTH,
    ))

    content, file_name = served(storage, download(client, challenge["id"]))

    assert file_name == f"{challenge['repo_name']}-dataset.zip"
    files = unzipped(content)
    assert set(files) == DATASET_FILES
    assert files["inputs.jsonl"] == MCQ_INPUTS
    sample = [json.loads(line) for line in files["sample_submission.jsonl"].decode().splitlines()]
    assert [row["id"] for row in sample] == ["q1", "q2"]
    readme = files["README.md"].decode()
    assert "`mcq_accuracy`" in readme and "higher is better" in readme
    assert "media" not in readme


def test_a_challenge_with_media_downloads_the_media_at_the_paths_the_inputs_name(
    client, admin_headers, category, storage
):
    archive = zip_of("images/p1.png", "images/p2.png")
    challenge = created(create_challenge(
        client, admin_headers, category, inputs=OCR_INPUTS, ground_truth=OCR_GROUND_TRUTH, media_archive=archive,
    ))

    content, _ = served(storage, download(client, challenge["id"]))

    files = unzipped(content)
    assert set(files) == DATASET_FILES | {"images/p1.png", "images/p2.png"}
    with zipfile.ZipFile(io.BytesIO(archive)) as media:
        for row in map(json.loads, files["inputs.jsonl"].decode().splitlines()):
            assert files[row["media"]] == media.read(row["media"])
    assert "`media`" in files["README.md"].decode()


def test_the_ground_truth_is_never_in_the_dataset(client, admin_headers, category, storage):
    challenge = created(create_challenge(
        client, admin_headers, category, scorer_name="mcq_accuracy",
        inputs=MCQ_INPUTS, ground_truth=MCQ_GROUND_TRUTH,
    ))

    content, _ = served(storage, download(client, challenge["id"]))

    for name, body in unzipped(content).items():
        assert "ground_truth" not in name
        for row in MCQ_GROUND_TRUTH.decode().splitlines():
            assert row.encode() not in body
    assert '"reference"' not in content.decode("latin-1")


def test_the_public_view_and_list_give_the_dataset_path_but_never_storage_keys(client, admin_headers, category):
    challenge = created(create_challenge(client, admin_headers, category))

    [listed] = client.get("/challenges/list").json()
    for view in (public_view(client, challenge["id"]), listed):
        assert view["dataset_download_url"] == f"/challenges/{challenge['id']}/download/dataset"
        assert not {"inputs_key", "media_archive_key", "ground_truth_key", "dataset_key"} & view.keys()
        assert "media_download_url" not in view


def test_the_link_of_a_public_challenge_needs_no_sign_in(client, admin_headers, category, storage):
    challenge = created(create_challenge(client, admin_headers, category))

    assert public_view(client, challenge["id"])["evaluation_id"] is None  # goes to GitHub
    response = client.get(f"/challenges/{challenge['id']}/download/dataset/link")

    assert response.status_code == 200, response.text
    assert response.json()["url"].startswith("http")
    assert len(storage.presigned_downloads) == 1


def test_the_dataset_is_stored_publicly_and_admins_see_its_key(client, admin_headers, category, storage):
    challenge = created(create_challenge(client, admin_headers, category))

    key = admin_read(client, challenge)["dataset_key"]

    assert key.startswith("evalai/public/") and key.endswith("/dataset.zip")
    assert storage.content_types[key] == "application/zip"


@pytest.mark.parametrize("file", ["inputs", "media", "ground_truth"])
def test_only_the_dataset_is_downloadable(client, admin_headers, category, storage, file):
    challenge = created(create_challenge(
        client, admin_headers, category, inputs=OCR_INPUTS, ground_truth=OCR_GROUND_TRUTH,
        media_archive=zip_of("images/p1.png", "images/p2.png"),
    ))

    response = client.get(f"/challenges/{challenge['id']}/download/{file}", follow_redirects=False)

    assert response.status_code == 404
    assert storage.presigned_downloads == []


def test_a_challenge_from_before_datasets_gets_one_from_the_backfill_script(
    client, admin_headers, category, db, storage, capsys
):
    from scripts.build_challenge_datasets import main

    archive = zip_of("images/p1.png", "images/p2.png")
    challenge = created(create_challenge(
        client, admin_headers, category, inputs=OCR_INPUTS, ground_truth=OCR_GROUND_TRUTH, media_archive=archive,
    ))
    storage.delete(admin_read(client, challenge)["dataset_key"])
    set_columns(db, challenge["id"], dataset_key=None)
    assert public_view(client, challenge["id"])["dataset_download_url"] is None
    assert client.get(f"/challenges/{challenge['id']}/download/dataset").status_code == 404

    assert main([], db=db, storage=storage) == 0  # dry run
    assert public_view(client, challenge["id"])["dataset_download_url"] is None
    assert main(["--execute"], db=db, storage=storage) == 0

    content, _ = served(storage, download(client, challenge["id"]))
    files = unzipped(content)
    assert set(files) == DATASET_FILES | {"images/p1.png", "images/p2.png"}
    assert files["inputs.jsonl"] == OCR_INPUTS
    assert main([], db=db, storage=storage) == 0
    assert "Dry run: 0 Challenge(s)" in capsys.readouterr().out
