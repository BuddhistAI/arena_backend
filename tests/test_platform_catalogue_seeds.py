"""Starter workflows remain usable, explicit templates rather than ranked evidence."""
from schemas.platform import ResourceCreate, WorkflowSetup
from service.resource_seed import INITIAL


def test_seeded_workflows_have_complete_schema_and_no_model_or_evaluation_claims():
    identifiers = [row["id"] for row in INITIAL]
    assert len(identifiers) == len(set(identifiers))
    starters = [row for row in INITIAL if row.get("source") == "BuddhistAI starter template"]
    assert {row["workflow"]["task"] for row in starters} == {"translation", "question_answer"}
    assert len(starters) == 2
    for row in starters:
        resource = ResourceCreate.model_validate({name: row[name] for name in ResourceCreate.model_fields if name in row})
        workflow = WorkflowSetup.model_validate(row["workflow"])
        assert resource.category == "workflows" and resource.url is None
        assert "starter" in resource.name.lower() and "not been evaluated" in resource.description
        assert workflow.model_ids == [] and workflow.skill_urls == []
        assert workflow.evaluation_id is None and row["evidence"] is None
        assert len(workflow.steps) >= 3 and workflow.prompt and workflow.notes
        assert "review" in " ".join(workflow.steps).lower()


def test_public_catalog_keeps_starter_steps_and_source_without_inference(client, model_gateway, initial_resources):
    response = client.get("/platform/resources?category=workflows")
    assert response.status_code == 200
    starters = [item for item in response.json()["items"] if item.get("source") == "BuddhistAI starter template"]
    assert len(starters) == 2
    assert all(item["workflow"]["prompt"] and item["workflow"]["steps"] for item in starters)
    assert all(item["evidence"] is None for item in starters)
    translated = client.get("/platform/resources?category=workflows&language=Tibetan&q=glossary").json()["items"]
    assert [item["id"] for item in translated] == ["buddhistai-starter-glossary-translation"]
    assert model_gateway.calls == []


def test_primary_tasks_and_grading_labels(client):
    response = client.get("/platform/options")
    assert response.status_code == 200
    options = response.json()
    assert [(item["id"], item["label"]) for item in options["tasks"][:2]] == [
        ("question_answer", "Buddhist Knowledge"), ("translation", "Buddhist Translation"),
    ]
    assert [(item["id"], item["label"]) for item in options["methods"]] == [
        ("human", "Human grading"), ("ai", "AI grading"), ("script", "Rule-based grading"),
    ]


def test_buddhistai_reference_links_use_main_docs():
    by_id = {row["id"]: row for row in INITIAL}
    assert by_id["buddhistai-learn"]["url"] == "https://buddhistai.org/docs?article=learn%2FREADME.md#reference"
    assert by_id["buddhistai-directory"]["url"] == "https://buddhistai.org/docs?article=directory%2FREADME.md#reference"
    assert by_id["buddhistai-gepa"]["url"] == "https://buddhistai.org/docs?article=learn%2Fimprove-your-skill-with-gepa.md#reference"
    assert all("buddhistai.github.io/knowledge-base" not in (row.get("url") or "") for row in INITIAL)
