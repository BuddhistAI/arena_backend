"""``GET /users`` lists every user with their email, so only an admin may
read it: 401 without a token, 403 for anyone else signed in."""


def test_an_admin_lists_every_user(client, make_user, headers_for):
    admin, pema = make_user("admin"), make_user(name="pema")

    response = client.get("/users", headers=headers_for(admin))

    assert response.status_code == 200, response.text
    listed = {user["id"]: user for user in response.json()}
    assert set(listed) == {admin.id, pema.id}
    assert listed[pema.id]["email"] == "pema@example.org"


def test_a_signed_in_non_admin_cannot_list_users(client, make_user, headers_for):
    make_user(name="pema")
    user = make_user()

    response = client.get("/users", headers=headers_for(user))

    assert response.status_code == 403, response.text
    assert "pema@example.org" not in response.text


def test_an_anonymous_visitor_cannot_list_users(client, make_user):
    make_user(name="pema")

    response = client.get("/users")

    assert response.status_code == 401, response.text
    assert "pema@example.org" not in response.text
