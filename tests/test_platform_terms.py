"""Task and tag names in each UI language.

A person adds a task or tag with its name in the language they write in and,
if they can, in the other UI languages. Evaluations keep storing the key, so
names can be added or corrected later without touching any evaluation. A
name an existing task or tag already has gives that one back instead of a
near-duplicate.
"""
from test_platform import draft, provider  # noqa: F401

PALI = {"en": "Align Pāli passages", "bo": "པཱ་ལིའི་ཚིག་ཚན་སྒྲིག་པ།"}


def add(client, headers, kind, names, source_language="en", status=200):
    response = client.post("/platform/terms", json={"kind": kind, "names": names, "source_language": source_language}, headers=headers)
    assert response.status_code == status, response.text
    return response.json()


def options(client, headers=None):
    response = client.get("/platform/options", headers=headers or {})
    assert response.status_code == 200
    return response.json()


def test_a_new_task_gets_a_stable_key_and_its_names(client, user_headers, provider):
    term = add(client, user_headers, "task", PALI)
    assert term["key"] == "align_pali_passages" and not term["existing"] and term["can_edit"]
    assert term["names"] == PALI
    draft(client, user_headers, task=term["key"])
    [task] = [item for item in options(client, user_headers)["tasks"] if item["id"] == term["key"]]
    assert task["names"] == PALI and task["label"] == "Align Pāli passages" and not task["built_in"]
    # Anyone who can see the evaluation sees the names, but cannot change them.
    [public] = [item for item in options(client)["tasks"] if item["id"] == term["key"]] or [None]
    assert public is None  # still a draft, so nobody else sees it


def test_a_task_needs_no_english_name(client, user_headers, provider):
    term = add(client, user_headers, "task", {"bo": "ཚིག་ཚན་སྒྲིག་པ།"}, "bo")
    assert term["key"].startswith("task_") and term["names"] == {"bo": "ཚིག་ཚན་སྒྲིག་པ།"}


def test_a_name_that_exists_in_any_language_gives_back_that_term(client, user_headers, provider):
    first = add(client, user_headers, "task", PALI)
    again = add(client, user_headers, "task", {"bo": " པཱ་ལིའི་ཚིག་ཚན་སྒྲིག་པ། "}, "bo")
    assert again["existing"] and again["key"] == first["key"]
    # A built-in task, by its id or English name, whatever the case.
    draft(client, user_headers)
    term = add(client, user_headers, "task", {"en": "questions & ANSWERS"})
    assert term["key"] == "question_answer" and term["names"] == {"en": "Buddhist Knowledge"}
    assert add(client, user_headers, "task", {"en": "Buddhist Knowledge"})["key"] == "question_answer"
    assert add(client, user_headers, "task", {"en": "translation"})["existing"]
    # A default tag by its Tibetan name.
    tag = add(client, user_headers, "tag", {"bo": "དབུ་མ།"}, "bo")
    assert tag["key"] == "Madhyamaka" and tag["existing"] and tag["names"]["zh-Hant"] == "中觀"


def test_others_private_terms_are_not_matched(client, user_headers, make_user, headers_for, provider):
    mine = add(client, user_headers, "task", PALI)
    draft(client, user_headers, task=mine["key"])
    other = headers_for(make_user("user", "other"))
    theirs = add(client, other, "task", PALI)
    assert not theirs["existing"] and theirs["key"] == "align_pali_passages_2"


def test_tags_are_keyed_by_the_name_written_first(client, user_headers, provider):
    tag = add(client, user_headers, "tag", {"bo": "སྒྲ་སྦྱོར་བམ་པོ་གཉིས་པ།", "en": "Madhyavyutpatti"}, "bo")
    assert tag["key"] == "སྒྲ་སྦྱོར་བམ་པོ་གཉིས་པ།"
    draft(client, user_headers, tags=[tag["key"]])
    terms = options(client, user_headers)["tag_terms"]
    assert terms[tag["key"]] == {"names": {"bo": "སྒྲ་སྦྱོར་བམ་པོ་གཉིས་པ།", "en": "Madhyavyutpatti"}, "can_edit": True}
    assert terms["Madhyamaka"]["names"] == {"en": "Madhyamaka", "bo": "དབུ་མ།", "zh-Hans": "中观", "zh-Hant": "中觀"}
    assert terms["Madhyamaka"]["can_edit"] is False


def test_names_are_checked(client, user_headers):
    add(client, user_headers, "task", {}, status=422)
    add(client, user_headers, "task", {"en": "   "}, status=422)
    add(client, user_headers, "task", {"fr": "Alignement"}, status=422)
    add(client, user_headers, "task", {"en": "x" * 81}, status=422)
    add(client, {}, "task", PALI, status=403)  # not signed in


def test_the_creator_or_an_admin_can_change_the_names(client, user_headers, admin_headers, make_user, headers_for, provider):
    term = add(client, user_headers, "task", PALI)
    draft(client, user_headers, task=term["key"])
    url = f"/platform/terms/task/{term['key']}"
    full = {**PALI, "zh-Hans": "对齐巴利文段落", "zh-Hant": "對齊巴利文段落"}
    response = client.patch(url, json={"names": full}, headers=user_headers)
    assert response.status_code == 200 and response.json()["names"] == full
    other = headers_for(make_user("user", "other"))
    assert client.patch(url, json={"names": PALI}, headers=other).status_code == 403
    assert client.patch(url, json={"names": {"en": ""}}, headers=admin_headers).status_code == 422
    assert client.patch(url, json={"names": {"en": "Pāli alignment"}}, headers=admin_headers).status_code == 200
    # The evaluation keeps its task; only the name changed.
    [task] = [item for item in options(client, user_headers)["tasks"] if item["id"] == term["key"]]
    assert task["names"] == {"en": "Pāli alignment"}
    assert client.patch("/platform/terms/task/translation", json={"names": {"en": "X"}}, headers=admin_headers).status_code == 409
    assert client.patch("/platform/terms/task/never_used", json={"names": {"en": "X"}}, headers=admin_headers).status_code == 404


def test_an_admin_can_name_a_default_tag_or_an_older_task(client, user_headers, admin_headers, provider):
    response = client.patch("/platform/terms/tag/Madhyamaka", json={"names": {"en": "Madhyamaka", "bo": "དབུ་མའི་ལྟ་བ།"}}, headers=admin_headers)
    assert response.status_code == 200
    # Stored names replace the defaults language by language; the others stay.
    assert response.json()["names"] == {"en": "Madhyamaka", "bo": "དབུ་མའི་ལྟ་བ།", "zh-Hans": "中观", "zh-Hant": "中觀"}
    assert client.patch("/platform/terms/tag/Madhyamaka", json={"names": {"en": "M"}}, headers=user_headers).status_code == 403


def test_a_task_typed_into_an_evaluation_gets_names_its_creator_can_complete(client, user_headers, provider):
    evaluation = draft(client, user_headers, task="Pāli alignment", tags=["རྒྱུད་བླ་མ།"])
    assert evaluation["task_names"] == {"en": "Pāli alignment"}
    assert evaluation["tag_names"] == {"རྒྱུད་བླ་མ།": {"bo": "རྒྱུད་བླ་མ།"}}
    response = client.patch("/platform/terms/task/Pāli alignment", json={"names": {"en": "Pāli alignment", "bo": "པཱ་ལི།"}}, headers=user_headers)
    assert response.status_code == 200
    detail = client.get(f"/platform/evaluations/{evaluation['id']}", headers=user_headers).json()
    assert detail["task_names"] == {"en": "Pāli alignment", "bo": "པཱ་ལི།"}


def test_search_finds_an_evaluation_by_a_tag_name_in_any_language(client, user_headers, provider):
    draft(client, user_headers)
    found = client.get("/platform/evaluations", params={"q": "中觀", "mine": True}, headers=user_headers).json()
    assert found["total"] == 1


def test_admins_see_which_names_are_missing(client, user_headers, admin_headers, provider):
    term = add(client, user_headers, "task", PALI)
    draft(client, user_headers, task=term["key"])
    assert client.get("/platform/terms", headers=user_headers).status_code == 403
    overview = client.get("/platform/terms", headers=admin_headers).json()
    assert overview["languages"] == ["en", "bo", "zh-Hans", "zh-Hant"]
    first = overview["items"][0]
    assert (first["kind"], first["key"], first["missing"], first["uses"]) == ("task", "align_pali_passages", ["zh-Hans", "zh-Hant"], 1)
    madhyamaka = next(item for item in overview["items"] if item["key"] == "Madhyamaka")
    assert madhyamaka["missing"] == [] and madhyamaka["default"] and madhyamaka["uses"] == 1
    assert not any(item["kind"] == "task" and item["key"] == "question_answer" for item in overview["items"])
