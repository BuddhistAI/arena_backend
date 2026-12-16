"""Admins keep the resource directory in the database, without a deployment."""
import uuid

import pytest

from service.resource_seed import INITIAL, seed
from test_platform import provider, draft, publish
from test_platform_workflows import workflow

BASE = "/platform/resources"


def entry(**changes):
    return {"name": "Digital Tengyur", "url": "https://example.org/tengyur", "category": "datasets",
            "description": "A searchable edition of the Tengyur.", "languages": ["Tibetan"], "tags": ["Tibetan Buddhism"], **changes}


def listed(client, **params):
    return {item["id"]: item for item in client.get(BASE, params=params).json()["items"]}


def managed(client, headers):
    return {item["id"]: item for item in client.get(f"{BASE}/manage", headers=headers).json()["items"]}


def test_initial_entries_keep_their_public_ids_and_content(client, initial_resources):
    items = listed(client)
    assert set(items) == {row["id"] for row in INITIAL}
    for row in INITIAL:
        item = items[row["id"]]
        assert {name: item[name] for name in ("name", "url", "category", "description", "languages", "tags", "links", "license")} == \
            {name: row[name] for name in ("name", "url", "category", "description", "languages", "tags", "links", "license")}
        assert item["source"] == row.get("source", "Curated directory") and item["workflow"] == row.get("workflow")


def test_seeding_again_neither_duplicates_nor_undoes_admin_changes(client, admin_headers, initial_resources, db):
    client.patch(f"{BASE}/monlam", json={"status": "archived"}, headers=admin_headers)
    client.put(f"{BASE}/botok", json=entry(name="Botok tokenizer"), headers=admin_headers)
    assert seed(db.connection()) == 0
    db.commit()
    items = listed(client)
    assert "monlam" not in items and items["botok"]["name"] == "Botok tokenizer"


def test_only_admins_manage_resources(client, user_headers, initial_resources):
    for headers, expected in ((None, 401), (user_headers, 403)):
        assert client.get(f"{BASE}/manage", headers=headers).status_code == expected
        assert client.post(BASE, json=entry(), headers=headers).status_code == expected
        assert client.put(f"{BASE}/monlam", json=entry(), headers=headers).status_code == expected
        assert client.patch(f"{BASE}/monlam", json={"status": "archived"}, headers=headers).status_code == expected
    assert listed(client)["monlam"]["name"] == "Monlam AI"


def test_admin_entry_is_listed_at_once_and_is_not_a_suggestion(client, admin_headers):
    created = client.post(BASE, json=entry(links=[{"label": "Data", "url": "https://example.org/data"}]), headers=admin_headers)
    assert created.status_code == 201, created.text
    item = listed(client)[created.json()["id"]]
    assert item["source"] == "Curated directory" and item["links"] == [{"label": "Data", "url": "https://example.org/data"}]
    assert client.get(f"{BASE}/suggestions", headers=admin_headers).json()["items"] == []


def test_edit_keeps_id_and_links_and_records_who_changed_it(client, make_user, headers_for, initial_resources):
    admin = make_user(role="admin", name="editor")
    edited = client.put(f"{BASE}/84000", json=entry(name="84000 translations"), headers=headers_for(admin))
    assert edited.status_code == 200, edited.text
    item = listed(client)["84000"]
    assert item["name"] == "84000 translations" and item["links"][0]["label"] == "Contact"
    assert "updated_by" not in item and "updated_at" not in item
    private = managed(client, headers_for(admin))["84000"]
    assert private["updated_by"] and private["updated_at"]
    assert managed(client, headers_for(admin))["monlam"]["updated_by"] is None
    client.put(f"{BASE}/84000", json=entry(links=[]), headers=headers_for(admin))
    assert listed(client)["84000"]["links"] == []


def test_archived_entry_is_hidden_until_restored(client, admin_headers, initial_resources):
    assert client.patch(f"{BASE}/monlam", json={"status": "archived"}, headers=admin_headers).status_code == 200
    assert "monlam" not in listed(client)
    assert managed(client, admin_headers)["monlam"]["status"] == "archived"
    assert client.patch(f"{BASE}/monlam", json={"status": "accepted"}, headers=admin_headers).status_code == 200
    assert "monlam" in listed(client)


def test_admin_can_fix_a_suggestion_before_accepting_it(client, user_headers, admin_headers):
    identifier = client.post(f"{BASE}/suggestions", json=entry(name="Digtal Tengyur"), headers=user_headers).json()["id"]
    assert client.patch(f"{BASE}/{identifier}", json={"status": "accepted"}, headers=admin_headers).status_code == 409
    assert client.put(f"{BASE}/{identifier}", json=entry(), headers=admin_headers).status_code == 200
    assert listed(client) == {} and managed(client, admin_headers) == {}
    client.patch(f"{BASE}/suggestions/{identifier}", json={"decision": "accepted"}, headers=admin_headers)
    item = listed(client)[identifier]
    assert item["name"] == "Digital Tengyur" and item["source"] == "Community contribution"


def test_declined_suggestions_stay_declined(client, user_headers, admin_headers):
    identifier = client.post(f"{BASE}/suggestions", json=entry(), headers=user_headers).json()["id"]
    client.patch(f"{BASE}/suggestions/{identifier}", json={"decision": "rejected"}, headers=admin_headers)
    assert client.put(f"{BASE}/{identifier}", json=entry(), headers=admin_headers).status_code == 409
    assert client.patch(f"{BASE}/{identifier}", json={"status": "accepted"}, headers=admin_headers).status_code == 409


@pytest.mark.parametrize("change", [{"url": None}, {"url": "javascript:alert(1)"}, {"category": "workflows"},
    {"links": [{"label": "Data", "url": "javascript:alert(1)"}]}, {"status": "accepted"}])
def test_admin_entries_are_validated(client, admin_headers, initial_resources, change):
    assert client.post(BASE, json=entry(**change), headers=admin_headers).status_code == 422
    assert client.put(f"{BASE}/monlam", json=entry(**change), headers=admin_headers).status_code == 422


@pytest.mark.parametrize("identifier", ["unknown", str(uuid.uuid4())])
def test_unknown_resource(client, admin_headers, identifier):
    assert client.put(f"{BASE}/{identifier}", json=entry(), headers=admin_headers).status_code == 404
    assert client.patch(f"{BASE}/{identifier}", json={"status": "archived"}, headers=admin_headers).status_code == 404


def test_admin_workflow_links_only_public_results_but_can_be_fixed_later(client, user_headers, admin_headers, provider):
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    body = workflow()
    body["workflow"]["evaluation_id"] = evaluation["id"]
    created = client.post(BASE, json=body, headers=admin_headers)
    assert created.status_code == 201, created.text
    identifier = created.json()["id"]
    client.patch(f"/platform/evaluations/{evaluation['id']}", json={"participant_access": "team", "result_visibility": "team"}, headers=user_headers)
    assert client.post(BASE, json=body, headers=admin_headers).status_code == 422
    assert client.put(f"{BASE}/{identifier}", json={**body, "name": "A renamed workflow"}, headers=admin_headers).status_code == 200
    item = listed(client)[identifier]
    assert item["name"] == "A renamed workflow" and item["workflow"]["evaluation_id"] is None
