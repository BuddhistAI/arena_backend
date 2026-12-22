import json
from test_platform import MODELS, category, draft, publish, provider, jsonl

from service.translation import DEFAULT_TRANSLATION_MODEL

ROOT = "/platform"
CREATE = ROOT + "/evaluations/with-inputs"
PREVIEW = ROOT + "/question-preview"
USAGE = ROOT + "/models/public-usage"


def setup(**changes):
    body = dict(name="New study", task="question_answer", input_language="en", output_language="en",
                methods=["human"], model_ids=MODELS, prompt="Answer with care.")
    return {"setup": json.dumps(dict(body, **changes))}


def test_plan_and_save(client, user_headers, provider):
    file = ("questions.csv", b'question,reference\n"What, exactly?",Yes\nWhy?,Because')
    assert client.post(ROOT+"/question-preview", files={"file": file}).status_code in (401, 403)
    preview = client.post(PREVIEW, files={"file": file}, headers=user_headers)
    assert preview.json() == dict(count=2, references=2, input_chars=18, reference_chars=10)
    assert not client.get(ROOT+"/evaluations?mine=true", headers=user_headers).json()["total"]
    result = client.post(CREATE, data=setup(), files={"inputs_file": file}, headers=user_headers)
    assert result.status_code == 201, result.text
    study = result.json()
    assert study["status"] == "draft" and study["dataset_case_count"] == 2
    assert study["question_preview"] == preview.json()
    assert "Because" not in result.text
    assert client.get(USAGE, headers=user_headers).json() == {}
    publish(client, user_headers, draft(client, user_headers, result_visibility="team"))
    assert client.get(USAGE, headers=user_headers).json() == {}
    public = publish(client, user_headers, study)
    assert public["question_count"] == 2
    assert "question_preview" not in public
    assert client.get(USAGE, headers=user_headers).json() == {key: 1 for key in MODELS}
    # Publishing generates no answer; it only puts the questions in both languages.
    assert {call.model_id for call in provider.calls} == {DEFAULT_TRANSLATION_MODEL}


def test_bad_upload_never_creates_a_draft(client, user_headers):
    for content, fields in [(b"One\nOne", setup()), (b"One", setup(methods=["ai"], reference_mode="reference")),
                            (b"One", setup(methods=["human", "script"]))]:
        response = client.post(CREATE, headers=user_headers, files={"inputs_file": ("q.txt", content)}, data=fields)
        assert response.status_code == 422
    assert client.get(ROOT+"/evaluations?mine=true", headers=user_headers).json()["total"] == 0


def test_create_benchmark_with_files(client, user_headers, category, storage):
    fields = setup(methods=["script"], model_ids=[], prompt=None, scorer={"name": "cer", "params": {"language": "en"}})
    fields["category_id"] = str(category.id)
    files = {"inputs_file": ("inputs.jsonl", jsonl({"id": "a", "input": "a source"})),
             "ground_truth_file": ("answers.jsonl", jsonl({"id": "b", "reference": "text"}))}
    assert client.post(CREATE, headers=user_headers, data=fields, files=files).status_code == 422
    assert not client.get(ROOT+"/evaluations?mine=true", headers=user_headers).json()["total"]
    files["ground_truth_file"] = ("answers.jsonl", jsonl({"id": "a", "reference": "text"}))
    response = client.post(CREATE, headers=user_headers, data=fields, files=files)
    assert response.status_code == 201, response.text
    assert response.json()["benchmark_id"] and response.json()["dataset_case_count"] == 1
