"""Self-contained, moderated workflow sharing with honest linked evidence."""
import pytest

from test_platform import provider, draft, publish, cases, queue_run, drain_ai


def workflow(**changes):
    body = {"name": "A careful Tibetan Q&A setup", "category": "workflows", "description": "How our team prepares and checks answers to Tibetan Buddhist questions.",
        "tags": ["Madhyamaka"], "languages": [], "workflow": {"task": "question_answer", "input_language": "bo", "output_language": "en",
        "model_ids": ["provider/model"], "prompt": "Explain the terms and acknowledge uncertainty.", "skill_urls": ["https://github.com/example/skills"],
        "steps": ["Prepare a source question.", "Run the model with the instructions.", "Ask a specialist to check the sources."], "notes": "Translation still needs human review."}}
    body.update(changes)
    return body


def test_self_contained_workflow_is_private_until_review_and_needs_no_website(client, user_headers, admin_headers, make_user, headers_for, provider):
    response = client.post("/platform/resources/suggestions", json=workflow(), headers=user_headers)
    assert response.status_code == 201, response.text
    suggestion = response.json()
    assert suggestion["url"] is None and suggestion["status"] == "pending"
    assert suggestion["workflow"]["steps"] and suggestion["evidence"] is None
    assert suggestion["id"] not in {item["id"] for item in client.get("/platform/resources?category=workflows").json()["items"]}
    outsider = make_user(name="other-workflow-author")
    assert client.get("/platform/resources/suggestions?mine=false", headers=headers_for(outsider)).json()["items"] == []
    reviewed = client.patch(f"/platform/resources/suggestions/{suggestion['id']}", json={"decision": "accepted"}, headers=admin_headers)
    assert reviewed.status_code == 200
    public = client.get("/platform/resources?category=workflows&language=Tibetan&q=provider/model").json()
    assert public["total"] == 1 and public["items"][0]["workflow"]["prompt"].startswith("Explain")
    assert public["items"][0]["evidence"] is None
    second = client.post("/platform/resources/suggestions", json=workflow(name="Another self-contained workflow"), headers=user_headers)
    assert second.status_code == 201  # NULL URLs must not collapse all workflows into one resource.
    assert provider.calls == []


@pytest.mark.parametrize("change", [{"workflow": None}, {"workflow": {"task": "q", "input_language": "en", "output_language": "en", "steps": []}},
    {"workflow": {"task": "q", "input_language": "en", "output_language": "en", "steps": ["Step"], "skill_urls": ["javascript:alert(1)"]}}])
def test_workflow_structure_and_link_validation(client, user_headers, change):
    assert client.post("/platform/resources/suggestions", json=workflow(**change), headers=user_headers).status_code == 422
    assert client.post("/platform/resources/suggestions", json={"name": "A guide", "category": "guides", "description": "An ordinary linked guide without a URL."}, headers=user_headers).status_code == 422


def test_workflow_evidence_distinguishes_available_results_without_verifying_the_setup(client, user_headers, admin_headers, provider, clock):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    payload = workflow()
    payload["workflow"]["evaluation_id"] = evaluation["id"]
    suggestion = client.post("/platform/resources/suggestions", json=payload, headers=user_headers).json()
    response = client.patch(f"/platform/resources/suggestions/{suggestion['id']}", json={"decision": "accepted"}, headers=admin_headers)
    assert response.status_code == 200, response.text
    resource = next(item for item in client.get("/platform/resources?category=workflows").json()["items"] if item["id"] == suggestion["id"])
    assert resource["evidence"]["has_results"] is False
    assert resource["evidence"]["relationship"] == "author_supplied_link"
    cases(client, user_headers, evaluation)
    queue_run(client, user_headers, evaluation)
    drain_ai(provider, clock)
    assert next(item for item in client.get("/platform/resources?category=workflows").json()["items"] if item["id"] == suggestion["id"])["evidence"]["has_results"] is True
    client.patch(f"/platform/evaluations/{evaluation['id']}", json={"participant_access": "team", "result_visibility": "team"}, headers=user_headers)
    public = next(item for item in client.get("/platform/resources?category=workflows").json()["items"] if item["id"] == suggestion["id"])
    assert public["evidence"] is None and public["workflow"]["evaluation_id"] is None


def test_private_evaluation_cannot_be_published_as_workflow_evidence(client, user_headers, admin_headers, provider):
    evaluation = publish(client, user_headers, draft(client, user_headers, participant_access="team", result_visibility="team"))
    payload = workflow()
    payload["workflow"]["evaluation_id"] = evaluation["id"]
    response = client.post("/platform/resources/suggestions", json=payload, headers=user_headers)
    assert response.status_code == 201
    reviewed = client.patch(f"/platform/resources/suggestions/{response.json()['id']}", json={"decision": "accepted"}, headers=admin_headers)
    assert reviewed.status_code == 422
    assert response.json()["id"] not in {item["id"] for item in client.get("/platform/resources?category=workflows").json()["items"]}
