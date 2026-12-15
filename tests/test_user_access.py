import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
import auth
from test_funding import funded, provider
from test_battle_start import start_battle

ROOT = "/platform/funding"
USERS = ROOT + "/admin/users"


def change(client, headers, target, action):
    return client.post(USERS, headers=headers, json={"user_id": target, "action": action})


def test_roles_and_block(client, admin_headers, user_headers, db, monkeypatch):
    uid = user_headers["Authorization"].split()[1]
    aid = admin_headers["Authorization"].split()[1]
    assert client.get(USERS).status_code == 401
    assert client.get(USERS, headers=user_headers).status_code == 403
    assert change(client, user_headers, uid, "promote").status_code == 403
    for action in ("block", "demote"):
        assert change(client, admin_headers, aid, action).status_code == 409
    assert change(client, admin_headers, uid, "promote").is_success
    listing = client.get(USERS, headers=user_headers, params={"q": uid.upper()}).json()
    assert listing["total"] == 1 and listing["items"][0]["is_self"]
    assert not listing["items"][0]["in_house"]
    assert change(client, admin_headers, uid, "demote").is_success
    assert client.get(USERS, headers=user_headers).status_code == 403
    assert change(client, admin_headers, uid, "block").is_success
    monkeypatch.setattr(auth, "auth0_verify_token", lambda token: {"sub": uid})
    token = HTTPAuthorizationCredentials(scheme="Bearer", credentials="test")
    for check in (auth.authenticate, auth.get_optional_user):
        with pytest.raises(HTTPException) as exc:
            check(token, db)
        assert exc.value.status_code == 403
    assert change(client, admin_headers, uid, "unblock").is_success
    db.expire_all()
    assert auth.authenticate(token, db).role == "user"


def test_budget_access(client, funded, user_headers, admin_headers):
    uid = user_headers["Authorization"].split()[1]
    path = ROOT + "/evaluation/" + funded["id"]
    transfer = dict(team="In-house", credits=1, usd=1)
    assert change(client, admin_headers, uid, "grant").is_success
    assert client.get(USERS, headers=user_headers).status_code == 403
    assert client.post(ROOT+"/admin/grants", headers=admin_headers, json=dict(
        target="team", identifier="In-house", credits=3, usd=4)).is_success
    assert client.post(path+"/transfer", headers=user_headers, json=transfer).is_success
    assert change(client, admin_headers, uid, "revoke").is_success
    assert client.post(path+"/transfer", headers=user_headers, json=transfer).status_code == 403
    assert change(client, admin_headers, uid, "grant").is_success
    assert change(client, admin_headers, uid, "block").is_success
    assert start_battle(client, admin_headers, funded["arena_id"]).status_code == 403
    assert change(client, admin_headers, uid, "grant").status_code == 409
    assert change(client, admin_headers, uid, "unblock").is_success
    assert client.get(path, headers=user_headers).json()["teams"] == []
