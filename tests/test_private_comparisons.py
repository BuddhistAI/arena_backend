from cryptography.fernet import Fernet
from arena_setup import openrouter_lists  # noqa: F401

ROOT = "/platform/personal"
MODEL = "anthropic/claude-sonnet-4.5"


def study(client, headers):
    profile = dict(name="My Claude", base_model=MODEL, notes="My glossary version 5")
    response = client.post(ROOT + "/profiles", headers=headers, json=profile)
    assert response.status_code == 200, response.text
    return dict(profile_id=response.json()["id"], model=MODEL, prompt="Translate to English",
                passages=[dict(source="ཆོས་", personal="Dharma", raw="Teaching"),
                          dict(source="དགེ་འདུན་", personal="Sangha", raw="Community")])


def test_private_manual_ballots(client, user_headers, admin_headers, model_gateway):
    assert client.get(ROOT).status_code in (401, 403)
    body = study(client, user_headers)
    path = ROOT + "/comparisons"
    assert client.post(path, headers=admin_headers, json=body).status_code == 404
    response = client.post(path, headers=user_headers, json=body)
    assert response.headers["cache-control"] == "private, no-store"
    first = response.json()
    path += "/" + first["id"]
    assert "scores" not in first and "results" not in first
    assert set(first["current"]) == {"source", "a", "b", "busy"}
    assert "glossary" not in response.text and "Sangha" not in response.text
    assert client.get(ROOT, headers=admin_headers).json() == dict(profiles=[], studies=[])
    assert client.get(path, headers=admin_headers).status_code == 404
    assert client.delete(path, headers=admin_headers).status_code == 404
    vote = path + "/0/vote"
    choice = "a" if first["current"]["a"] == "Dharma" else "b"
    assert client.post(vote, headers=admin_headers, json={"choice": choice}).status_code == 404
    second = client.post(vote, headers=user_headers, json={"choice": choice}).json()
    assert second["reviewed"] == 1 and "scores" not in second
    assert "scores" not in client.get(ROOT, headers=user_headers).json()["studies"][0]
    assert client.post(vote, headers=user_headers, json={"choice": choice}).status_code == 409
    done = client.post(path + "/1/vote", headers=user_headers, json={"choice": "tie"}).json()
    assert done["scores"] == dict(personal=1, raw=0, tie=1, neither=0)
    assert done["results"][0]["personal"] == "Dharma"
    profile = ROOT + "/profiles/" + body["profile_id"]
    assert client.put(profile, headers=admin_headers, json={"name": "Other"}).status_code == 404
    assert client.put(profile, headers=user_headers, json={"name": "Claude v2"}).status_code == 200
    assert client.post(ROOT + "/comparisons", headers=user_headers, json=body).json()["name"] == "Claude v2"
    assert client.delete(profile, headers=user_headers).status_code == 200
    assert client.get(path, headers=user_headers).json()["name"] == "My Claude"
    assert client.delete(path, headers=user_headers).status_code == 200
    assert client.get(path, headers=user_headers).status_code == 404
    assert not model_gateway.calls


def test_private_generation_uses_only_own_key(client, db, make_user, headers_for, model_gateway, monkeypatch):
    from service import funding
    monkeypatch.setenv("STUDIO_KEY_ENCRYPTION", Fernet.generate_key().decode())
    owner = make_user()
    headers = headers_for(owner)
    body = study(client, headers)
    path = ROOT + "/comparisons"
    del body["passages"][0]["raw"]
    assert client.post(path, headers=headers, json=body).status_code == 422
    body["passages"].pop()
    funding.save_key(db, None, "shared")
    assert client.post(path, headers=headers, json=body).status_code == 409
    funding.save_key(db, owner.id, "personal")
    openrouter_lists(model_gateway, {MODEL: "Claude"})
    def personal(key):
        assert funding.decrypt(key) == "personal"
        return model_gateway
    monkeypatch.setattr(funding, "gateway", personal)
    result = client.post(path, headers=headers, json=body).json()
    assert not model_gateway.calls
    path += "/" + result["id"] + "/0"
    assert client.post(path + "/vote", headers=headers, json={"choice": "a"}).status_code == 409
    answer = client.post(path + "/generate", headers=headers)
    assert answer.status_code == 200, answer.text
    assert client.post(path + "/generate", headers=headers).status_code == 409
    call, = model_gateway.calls
    assert call.system == body["prompt"] and call.user == "ཆོས་"
    assert call.model_id == MODEL and call.settings.max_prompt_price is not None
