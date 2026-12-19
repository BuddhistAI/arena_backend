"""Smoke tests proving the API test harness works end to end."""

import pytest


@pytest.mark.parametrize("run", [1, 2])
def test_a_stored_category_is_listed(client, db, make_user, run):
    # Running twice with the same name proves rows are cleaned between tests:
    # category names are unique.
    from models import Category

    owner = make_user("admin")
    db.add(Category(name="OCR", created_by=owner.id, updated_by=owner.id))
    db.commit()

    listed = client.get("/categories")
    assert listed.status_code == 200
    assert [c["name"] for c in listed.json()] == ["OCR"]


def test_request_without_a_token_is_rejected(client):
    response = client.get("/challenges/admin/list")
    assert response.status_code in (401, 403)
