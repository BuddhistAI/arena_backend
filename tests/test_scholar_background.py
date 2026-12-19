"""A person's scholarly background on their profile."""
from models.scholar import ScholarEducation, ScholarProfile
from models.user import User

FULL = {
    "background": "monastic",
    "title": "  Geshe ",
    "education": [
        {"institution_type": "monastic_college", "name": "Drepung  Gomang", "tradition": "geluk", "degree": "Geshe Lharampa"},
        {"institution_type": "university", "name": "Sarnath CIHTS", "tradition": None, "degree": ""},
    ],
    "languages": [{"language": "classical_tibetan", "level": "native"}, {"language": "english", "level": "read"}],
    "expertise": ["Madhyamaka", " Pramāṇa ", "Madhyamaka"],
    "public": False,
}


def test_empty_until_added_then_saved_as_given(client, user_headers):
    empty = client.get("/users/me/background", headers=user_headers)
    assert empty.status_code == 200
    assert empty.json() == {"background": None, "title": None, "education": [], "languages": [], "expertise": [], "public": False}

    saved = client.put("/users/me/background", headers=user_headers, json=FULL)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["title"] == "Geshe"
    assert body["education"] == [
        {"institution_type": "monastic_college", "name": "Drepung Gomang", "tradition": "geluk", "degree": "Geshe Lharampa"},
        {"institution_type": "university", "name": "Sarnath CIHTS", "tradition": None, "degree": None},
    ]
    assert body["expertise"] == ["Madhyamaka", "Pramāṇa"]
    assert client.get("/users/me/background", headers=user_headers).json() == body

    # Saving again replaces everything, schools included, in the new order.
    again = client.put("/users/me/background", headers=user_headers, json={
        "education": [{"name": "Sarnath CIHTS"}], "languages": [], "public": True})
    assert again.json()["education"] == [{"institution_type": None, "name": "Sarnath CIHTS", "tradition": None, "degree": None}]
    assert again.json()["background"] is None and again.json()["public"] is True


def test_values_are_checked(client, user_headers):
    def put(**change):
        return client.put("/users/me/background", headers=user_headers, json={**FULL, **change}).status_code

    assert put(background="abbot") == 422
    assert put(education=[{"name": "  "}]) == 422
    assert put(education=[{"name": "x", "tradition": "zen"}]) == 422
    assert put(education=[{"name": "x" * 121}]) == 422
    assert put(education=[{"name": "x"}] * 11) == 422
    assert put(languages=[{"language": "pali", "level": "read"}, {"language": "pali", "level": "native"}]) == 422
    assert put(languages=[{"language": "pali", "level": "fluent"}]) == 422
    assert put(expertise=["x" * 81]) == 422
    assert put(role="admin") == 422
    assert client.get("/users/me/background").status_code in (401, 403)
    assert client.put("/users/me/background", json=FULL).status_code in (401, 403)


def test_shared_only_with_evaluation_managers_when_public(client, admin_headers, make_user, headers_for, db):
    from test_platform import draft

    reviewer = make_user(name="gomang-reviewer")
    mine = headers_for(reviewer)
    assert client.put("/users/me/background", headers=mine, json=FULL).status_code == 200
    evaluation = draft(client, admin_headers)
    path = f"/platform/evaluations/{evaluation['id']}/members"
    added = client.post(path, headers=admin_headers, json={"username_or_email": reviewer.username})
    assert added.status_code == 201, added.text
    assert [item["background"] for item in added.json()["items"]] == [None]

    client.put("/users/me/background", headers=mine, json={**FULL, "public": True})
    shared = client.get(path, headers=admin_headers).json()["items"][0]["background"]
    assert shared["title"] == "Geshe" and shared["education"][0]["name"] == "Drepung Gomang"

    # Shared but empty shows nothing.
    client.put("/users/me/background", headers=mine, json={"public": True})
    assert client.get(path, headers=admin_headers).json()["items"][0]["background"] is None


def test_removed_with_the_account(client, make_user, headers_for, db):
    person = make_user(name="leaving-scholar")
    person_id = person.id
    assert client.put("/users/me/background", headers=headers_for(person), json=FULL).status_code == 200
    assert client.delete("/users/me", headers=headers_for(person)).status_code == 200
    db.expire_all()
    assert db.get(User, person_id) is None
    assert db.get(ScholarProfile, person_id) is None
    assert db.query(ScholarEducation).filter_by(user_id=person_id).count() == 0
