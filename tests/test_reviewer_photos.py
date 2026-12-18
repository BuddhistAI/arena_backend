"""Reviewer photos: an evaluation manager uploads a photo for a reviewer who
has none; it is shown in every evaluation they review."""
import io

import pytest
from PIL import Image

from test_platform import draft, provider  # noqa: F401  (provider is a fixture)


def image_bytes(format="PNG", size=(640, 480), color=(200, 30, 30), exif=None):
    out = io.BytesIO()
    image = Image.new("RGB", size, color)
    image.save(out, format=format, **({"exif": exif} if exif is not None else {}))
    return out.getvalue()


def members_path(evaluation):
    return f"/platform/evaluations/{evaluation['id']}/members"


def photo_path(evaluation, user):
    return f"{members_path(evaluation)}/{user.id}/photo"


def upload(client, headers, evaluation, user, content, name="photo.png"):
    return client.post(photo_path(evaluation, user), headers=headers, files={"file": (name, content, "image/png")})


@pytest.fixture
def team(client, user_headers, provider, make_user):  # noqa: F811
    evaluation = draft(client, user_headers)
    reviewer = make_user(name="photo-reviewer")
    added = client.post(members_path(evaluation), headers=user_headers, json={"username_or_email": reviewer.username})
    assert added.status_code == 201, added.text
    return evaluation, reviewer


def member(client, headers, evaluation, user):
    rows = client.get(members_path(evaluation), headers=headers).json()["items"]
    return next(row for row in rows if row["user_id"] == user.id)


def test_reviewer_without_photo_gets_one_stored_as_a_small_webp(client, user_headers, team, storage, db):
    from models.user import User
    evaluation, reviewer = team
    db.get(User, reviewer.id).picture = "https://auth0.example/avatar.png"
    db.commit()
    before = member(client, user_headers, evaluation, reviewer)
    # The Auth0 picture is never offered as a reviewer photo.
    assert before["photo_url"] is None and before["can_change_photo"]

    response = upload(client, user_headers, evaluation, reviewer, image_bytes(size=(1200, 800)))
    assert response.status_code == 200, response.text

    after = member(client, user_headers, evaluation, reviewer)
    assert after["photo_url"] == response.json()["photo_url"]
    [key] = [key for key in storage.objects if "/reviewer-photos/" in key]
    assert key.startswith("evalai/public/reviewer-photos/") and key.endswith(".webp")
    with Image.open(io.BytesIO(storage.objects[key])) as stored:
        assert stored.format == "WEBP" and stored.size == (256, 256)


def test_photo_follows_the_reviewer_into_other_evaluations(client, user_headers, team):
    evaluation, reviewer = team
    assert upload(client, user_headers, evaluation, reviewer, image_bytes()).status_code == 200
    other = draft(client, user_headers, name="Another evaluation")
    client.post(members_path(other), headers=user_headers, json={"username_or_email": reviewer.username})
    assert member(client, user_headers, other, reviewer)["photo_url"]


def test_replacing_deletes_the_old_object_and_removing_clears_it(client, user_headers, team, storage):
    evaluation, reviewer = team
    upload(client, user_headers, evaluation, reviewer, image_bytes(color=(0, 0, 255)))
    [first] = [key for key in storage.objects if "/reviewer-photos/" in key]
    assert upload(client, user_headers, evaluation, reviewer, image_bytes(color=(0, 255, 0))).status_code == 200
    [second] = [key for key in storage.objects if "/reviewer-photos/" in key]
    assert second != first

    assert client.delete(photo_path(evaluation, reviewer), headers=user_headers).status_code == 204
    assert not [key for key in storage.objects if "/reviewer-photos/" in key]
    assert member(client, user_headers, evaluation, reviewer)["photo_url"] is None
    assert client.delete(photo_path(evaluation, reviewer), headers=user_headers).status_code == 404


def test_another_manager_cannot_replace_a_photo_but_an_admin_can(
    client, user_headers, team, make_user, headers_for, admin_headers,
):
    evaluation, reviewer = team
    assert upload(client, user_headers, evaluation, reviewer, image_bytes()).status_code == 200
    other_owner = headers_for(make_user(name="other-owner"))
    theirs = draft(client, other_owner, name="Their evaluation")
    client.post(members_path(theirs), headers=other_owner, json={"username_or_email": reviewer.username})

    assert member(client, other_owner, theirs, reviewer)["can_change_photo"] is False
    assert upload(client, other_owner, theirs, reviewer, image_bytes()).status_code == 403
    assert client.delete(photo_path(theirs, reviewer), headers=other_owner).status_code == 403
    assert upload(client, admin_headers, theirs, reviewer, image_bytes()).status_code == 200


def test_only_managers_and_only_for_their_own_reviewers(client, user_headers, team, make_user, headers_for):
    evaluation, reviewer = team
    outsider = make_user(name="photo-outsider")
    # A reviewer cannot use the evaluation's routes; their own is on /users/me/photo.
    assert upload(client, headers_for(reviewer), evaluation, reviewer, image_bytes()).status_code in (403, 404)
    # A manager cannot set a photo for someone outside their team.
    assert upload(client, user_headers, evaluation, outsider, image_bytes()).status_code == 404


@pytest.mark.parametrize("content, name", [
    (b"", "empty.png"),
    (b"not an image at all", "fake.png"),
    (image_bytes(format="GIF"), "anim.gif"),
    (b"x" * (5 * 1024 * 1024 + 1), "huge.png"),
])
def test_refuses_files_that_are_not_usable_images(client, user_headers, team, storage, content, name):
    evaluation, reviewer = team
    response = upload(client, user_headers, evaluation, reviewer, content, name=name)
    assert response.status_code == 422, response.text
    assert not [key for key in storage.objects if "/reviewer-photos/" in key]


def test_exif_rotation_is_applied_and_metadata_dropped():
    from service.reviewer_photos import normalize
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90° clockwise
    exif[0x010F] = "SecretCam"  # Make
    tall = Image.new("RGB", (400, 200), (255, 255, 255))
    tall.paste((0, 0, 0), (0, 0, 200, 200))  # left half black
    out = io.BytesIO()
    tall.save(out, format="JPEG", exif=exif)
    with Image.open(io.BytesIO(normalize(out.getvalue()))) as result:
        assert not result.getexif()
        # After rotating 90° clockwise, the black half is on top.
        assert result.convert("L").getpixel((128, 10)) < 60
        assert result.convert("L").getpixel((128, 245)) > 200


def my_photo(client, headers, content, name="me.png"):
    return client.post("/users/me/photo", headers=headers, files={"file": (name, content, "image/png")})


def test_a_person_sets_and_removes_their_own_photo(client, make_user, headers_for, storage):
    me = headers_for(make_user(name="self-photo"))
    assert client.get("/users/me", headers=me).json()["photo_url"] is None
    response = my_photo(client, me, image_bytes())
    assert response.status_code == 200, response.text
    assert client.get("/users/me", headers=me).json()["photo_url"] == response.json()["photo_url"]
    assert my_photo(client, me, b"nope").status_code == 422

    assert client.delete("/users/me/photo", headers=me).status_code == 204
    assert client.get("/users/me", headers=me).json()["photo_url"] is None
    assert not [key for key in storage.objects if "/reviewer-photos/" in key]
    assert client.delete("/users/me/photo", headers=me).status_code == 404


def test_a_person_can_replace_a_managers_photo_and_then_it_is_theirs(client, user_headers, team, headers_for):
    evaluation, reviewer = team
    assert upload(client, user_headers, evaluation, reviewer, image_bytes(color=(0, 0, 255))).status_code == 200
    manager_set = client.get("/users/me", headers=headers_for(reviewer)).json()["photo_url"]
    assert manager_set

    assert my_photo(client, headers_for(reviewer), image_bytes(color=(0, 255, 0))).status_code == 200
    mine = client.get("/users/me", headers=headers_for(reviewer)).json()["photo_url"]
    assert mine and mine != manager_set
    # The reviewer list shows the same photo, and the manager can no longer change it.
    row = member(client, user_headers, evaluation, reviewer)
    assert row["photo_url"] == mine and row["can_change_photo"] is False
    assert upload(client, user_headers, evaluation, reviewer, image_bytes()).status_code == 403


def test_a_person_can_remove_a_photo_a_manager_uploaded(client, user_headers, team, headers_for):
    evaluation, reviewer = team
    upload(client, user_headers, evaluation, reviewer, image_bytes())
    assert client.delete("/users/me/photo", headers=headers_for(reviewer)).status_code == 204
    assert member(client, user_headers, evaluation, reviewer)["photo_url"] is None
