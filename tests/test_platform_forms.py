"""Report an AI mistake, Get help with an evaluation, card gifts and the
Community inbox (``routers/platform_forms.py``), plus the repeated task filter
and the list of tasks with results that Find AI uses."""
import datetime
import re

import pytest

from test_platform import draft, provider  # noqa: F401

REPORT = dict(task="translation", ai_name="ChatGPT, free plan", language="Tibetan to English",
              question="Translate: སེམས་ཅན་ཐམས་ཅད།", answer="All mind things.", problem="It should be 'all sentient beings'.",
              may_share=True)


def report(client, headers=None, **changes):
    return client.post("/platform/mistake-reports", json={**REPORT, **changes}, headers=headers or {})


class FakeRedis:
    """Enough of a Redis client for the per-sender counter."""

    def __init__(self):
        self.counts = {}

    def pipeline(self):
        outer = self

        class Pipe:
            def __init__(self):
                self.ops = []

            def incr(self, key):
                self.ops.append(("incr", key))

            def expire(self, key, seconds):
                self.ops.append(("expire", key))

            def execute(self):
                result = []
                for op, key in self.ops:
                    if op == "incr":
                        outer.counts[key] = outer.counts.get(key, 0) + 1
                        result.append(outer.counts[key])
                    else:
                        result.append(True)
                return result

        return Pipe()


@pytest.fixture
def fake_redis(monkeypatch):
    from service import platform_forms
    fake = FakeRedis()
    monkeypatch.setattr(platform_forms, "_redis", lambda: fake)
    return fake


# --- Report an AI mistake --------------------------------------------------

def test_anyone_can_report_a_mistake_and_only_admins_read_it(client, user_headers, admin_headers):
    response = report(client)
    assert response.status_code == 201, response.text
    body = response.json()
    assert re.fullmatch(r"R-[A-HJ-NP-Z2-9]{8}", body["reference"])
    assert body["status"] == "new" and body["linked_to_account"] is False

    assert client.get("/platform/admin/mistake-reports").status_code == 401
    assert client.get("/platform/admin/mistake-reports", headers=user_headers).status_code == 403
    listed = client.get("/platform/admin/mistake-reports", headers=admin_headers).json()
    assert listed["total"] == 1
    item = listed["items"][0]
    assert item["reference"] == body["reference"] and item["answer"] == REPORT["answer"]
    assert not any("ip" in key or "address" in key for key in item)


def test_a_signed_in_report_is_linked_to_the_account(client, user_headers):
    assert report(client, user_headers).json()["linked_to_account"] is True


@pytest.mark.parametrize("changes", [
    dict(may_share=False),
    dict(question="   "),
    dict(answer="x" * 10001),
    dict(task="poetry"),
    dict(email="not an email"),
    dict(conversation_url="javascript:alert(1)"),
    dict(extra_field="anything"),
])
def test_a_report_with_a_wrong_field_is_refused(client, changes):
    assert report(client, **changes).status_code == 422


def test_a_report_without_consent_is_refused(client):
    body = {key: value for key, value in REPORT.items() if key != "may_share"}
    assert client.post("/platform/mistake-reports", json=body).status_code == 422


def test_the_hidden_field_refuses_the_report_and_saves_nothing(client, admin_headers):
    response = report(client, leave_empty="http://spam.example")
    assert response.status_code == 400
    assert "not sent" in response.json()["detail"]
    assert client.get("/platform/admin/mistake-reports", headers=admin_headers).json()["total"] == 0


def test_a_body_over_the_limit_is_refused(client):
    huge = {**REPORT, "source": "x" * 300_000}
    assert client.post("/platform/mistake-reports", json=huge).status_code == 413


def test_tibetan_text_at_every_maximum_fits_the_body_limit(client):
    tibetan = "ཀ"  # three bytes in UTF-8
    full = {**REPORT, "question": tibetan * 5000, "answer": tibetan * 10000, "problem": tibetan * 5000,
            "source": tibetan * 2000, "ai_name": tibetan * 200, "language": tibetan * 200}
    assert client.post("/platform/mistake-reports", json=full).status_code == 201


def test_the_daily_total_stops_reports(client, monkeypatch, clock):
    from service import platform_forms
    monkeypatch.setitem(platform_forms.DAILY_TOTAL, "report", 2)
    assert report(client).status_code == 201
    assert report(client).status_code == 201
    refused = report(client)
    assert refused.status_code == 429 and refused.json()["detail"] == "Too many reports were sent. Try again later."
    clock.set(clock() + datetime.timedelta(days=1, minutes=1))
    assert report(client).status_code == 201


def test_one_sender_is_limited_per_hour_but_others_are_not(client, fake_redis):
    sender = {"X-Forwarded-For": "203.0.113.7, 10.0.0.1"}
    for _ in range(5):
        assert report(client, sender).status_code == 201
    assert report(client, sender).status_code == 429
    assert report(client, {"X-Forwarded-For": "198.51.100.9"}).status_code == 201
    assert all("203.0.113.7" not in key for key in fake_redis.counts)


def test_reports_still_work_when_redis_is_down(client):
    # The test app's cache has no pipeline, like a Redis that cannot be reached.
    for _ in range(7):
        assert report(client).status_code == 201


def test_an_admin_sets_a_status_and_deletes_a_report(client, admin_headers):
    ref = report(client).json()["reference"]
    path = f"/platform/admin/mistake-reports/{ref}"
    assert client.patch(path, json={"status": "kept"}, headers=admin_headers).json()["status"] == "kept"
    assert client.patch(path, json={"status": "published"}, headers=admin_headers).status_code == 422
    assert client.get("/platform/admin/mistake-reports?status=kept", headers=admin_headers).json()["total"] == 1
    assert client.delete(path, headers=admin_headers).status_code == 204
    assert client.delete(path, headers=admin_headers).status_code == 404


# --- Get help with an evaluation -------------------------------------------

HELP = dict(goal="Which AI translates Tibetan prayers best into French?", task="translation",
            input_language="bo", output_language="fr", material_kind="own", material="40 short prayers, our own translations.",
            has_answers="some", graders="need_help", limit_usd="20", requirements="Keep the prayers private.",
            plan="Approach: AI grading with your correct answers.", ui_language="en")


def test_help_needs_an_account(client):
    assert client.post("/platform/help-requests", json=HELP).status_code in (401, 403)


def test_a_help_request_has_a_reference_a_status_and_a_team_note(client, make_user, headers_for, admin_headers):
    person = make_user("user")
    mine = headers_for(person)
    sent = client.post("/platform/help-requests", json=HELP, headers=mine)
    assert sent.status_code == 201, sent.text
    body = sent.json()
    assert re.fullmatch(r"H-[A-HJ-NP-Z2-9]{8}", body["reference"])
    assert body["status"] == "new" and body["email"] == person.email

    admin_view = client.get("/platform/admin/help-requests", headers=admin_headers).json()["items"][0]
    assert admin_view["answers"]["graders"] == "need_help" and admin_view["plan"].startswith("Approach")
    update = {"status": "in_contact", "team_note": "We wrote to you by email.", "evaluation_id": ""}
    assert client.patch(f"/platform/admin/help-requests/{body['reference']}", json=update, headers=admin_headers).status_code == 200

    listed = client.get("/platform/help-requests/mine", headers=mine).json()["items"]
    assert listed[0]["status"] == "in_contact" and listed[0]["team_note"] == "We wrote to you by email."
    assert "answers" not in listed[0] and "plan" not in listed[0]


def test_only_the_requester_can_withdraw_a_request(client, make_user, headers_for, user_headers):
    owner = headers_for(make_user("user"))
    ref = client.post("/platform/help-requests", json=HELP, headers=owner).json()["reference"]
    assert client.post(f"/platform/help-requests/{ref}/withdraw", headers=user_headers).status_code == 404
    withdrawn = client.post(f"/platform/help-requests/{ref}/withdraw", headers=owner).json()
    assert withdrawn["status"] == "closed" and withdrawn["withdrawn"] is True


def test_one_account_sends_at_most_five_requests_a_day(client, user_headers):
    for _ in range(5):
        assert client.post("/platform/help-requests", json=HELP, headers=user_headers).status_code == 201
    refused = client.post("/platform/help-requests", json=HELP, headers=user_headers)
    assert refused.status_code == 429 and "Try again tomorrow" in refused.json()["detail"]


def test_a_help_request_without_a_goal_is_refused(client, user_headers):
    assert client.post("/platform/help-requests", json={**HELP, "goal": "  "}, headers=user_headers).status_code == 422


# --- Card gifts --------------------------------------------------------------

def gift(client, headers=None, **changes):
    return client.post("/platform/support/gifts", json={"purpose": "testing", **changes}, headers=headers or {})


def test_a_gift_gives_the_payment_page_with_our_reference(client, monkeypatch):
    monkeypatch.delenv("PLATFORM_DONATION_URL", raising=False)
    response = gift(client, ui_language="zh-Hans")
    assert response.status_code == 201, response.text
    body = response.json()
    assert re.fullmatch(r"G-[A-HJ-NP-Z2-9]{8}", body["reference"])
    assert body["payment_url"] == f"https://donate.stripe.com/28E5kv6gpdEu5vx3EkcZa00?client_reference_id={body['reference']}&locale=zh"
    # No locale for Tibetan; an existing query is kept.
    monkeypatch.setenv("PLATFORM_DONATION_URL", "https://pay.example.org/give?campaign=ai")
    tibetan = gift(client, ui_language="bo").json()
    assert tibetan["payment_url"] == f"https://pay.example.org/give?campaign=ai&client_reference_id={tibetan['reference']}"


def test_support_says_where_to_pay(client, monkeypatch):
    monkeypatch.delenv("PLATFORM_DONATION_URL", raising=False)
    support = client.get("/platform/support").json()
    assert support["donation_url"] == "https://donate.stripe.com/28E5kv6gpdEu5vx3EkcZa00"
    assert support["supporters"] == []


@pytest.mark.parametrize("value", ["", "http://pay.example.org/give", "javascript:alert(1)"])
def test_card_gifts_are_off_without_a_safe_payment_address(client, monkeypatch, value):
    monkeypatch.setenv("PLATFORM_DONATION_URL", value)
    assert client.get("/platform/support").json()["donation_url"] is None
    response = gift(client)
    assert response.status_code == 503 and "offer form" in response.json()["detail"]


def test_a_name_is_required_only_when_the_donor_wants_one(client):
    assert gift(client, show_name=True).status_code == 422
    assert gift(client, show_name=False, display_name="Ignored").status_code == 201


def test_a_name_is_public_only_after_payment_and_approval(client, admin_headers):
    ref = gift(client, show_name=True, display_name="Sangha of the North", email="giver@example.org").json()["reference"]
    path = f"/platform/admin/gifts/{ref}"
    names = lambda: client.get("/platform/support").json()["supporters"]  # noqa: E731
    assert names() == []
    client.patch(path, json={"status": "received", "amount_received": "50"}, headers=admin_headers)
    assert names() == []  # paid, but the name is not approved yet
    approved = client.patch(path, json={"display_name": "Sangha of the North (Oslo)", "name_approved": True}, headers=admin_headers).json()
    assert approved["name_approved"] is True and approved["currency"] == "CAD"
    assert names() == [{"name": "Sangha of the North (Oslo)"}]
    support = client.get("/platform/support").text
    assert "giver@example.org" not in support and "50" not in support.split("supporters")[1]
    # The donor asks to remove the name.
    client.patch(path, json={"show_name": False}, headers=admin_headers)
    assert names() == []


def test_an_anonymous_gift_is_never_named(client, admin_headers):
    ref = gift(client).json()["reference"]
    response = client.patch(f"/platform/admin/gifts/{ref}", json={"status": "received", "name_approved": True}, headers=admin_headers)
    assert response.json()["name_approved"] is False
    assert client.get("/platform/support").json()["supporters"] == []


def test_the_same_name_is_listed_once(client, admin_headers):
    for name in ("Tara Foundation", "tara foundation "):
        ref = gift(client, show_name=True, display_name=name).json()["reference"]
        client.patch(f"/platform/admin/gifts/{ref}", json={"status": "received", "name_approved": True}, headers=admin_headers)
    assert len(client.get("/platform/support").json()["supporters"]) == 1


def test_the_hidden_field_and_the_daily_total_protect_gifts(client, monkeypatch):
    from service import platform_forms
    assert gift(client, leave_empty="x").status_code == 400
    monkeypatch.setitem(platform_forms.DAILY_TOTAL, "gift", 1)
    assert gift(client).status_code == 201
    refused = gift(client)
    assert refused.status_code == 429 and refused.json()["detail"] == "Too many gifts were started. Try again later."


# --- Community inbox -------------------------------------------------------------

def test_the_inbox_counts_new_items_and_hides_old_unpaid_gifts(client, admin_headers, user_headers, clock):
    report(client)
    client.post("/platform/help-requests", json=HELP, headers=user_headers)
    gift(client)
    assert client.get("/platform/admin/inbox/summary", headers=user_headers).status_code == 403
    summary = client.get("/platform/admin/inbox/summary", headers=admin_headers).json()
    assert summary == {"reports": 1, "help_requests": 1, "gifts": 1, "total": 3}

    clock.set(clock() + datetime.timedelta(days=31))
    assert client.get("/platform/admin/inbox/summary", headers=admin_headers).json()["gifts"] == 0
    assert client.get("/platform/admin/gifts", headers=admin_headers).json()["total"] == 0
    assert client.get("/platform/admin/gifts?old=true", headers=admin_headers).json()["total"] == 1


def test_inbox_lists_are_paged(client, admin_headers, monkeypatch):
    from service import platform_forms
    monkeypatch.setitem(platform_forms.DAILY_TOTAL, "report", 1000)
    for _ in range(23):
        report(client)
    first = client.get("/platform/admin/mistake-reports", headers=admin_headers).json()
    second = client.get("/platform/admin/mistake-reports?offset=20", headers=admin_headers).json()
    assert first["total"] == 23 and len(first["items"]) == 20 and len(second["items"]) == 3


# --- Find AI: several tasks, and the tasks with results -----------------------------

def test_the_task_filter_can_be_repeated(client, user_headers, provider):  # noqa: F811
    for task in ("ocr", "transcription", "translation"):
        draft(client, user_headers, task=task, methods=["human"])
    tasks = lambda query: sorted(item["task"] for item in client.get(f"/platform/evaluations?mine=true&{query}", headers=user_headers).json()["items"])  # noqa: E731
    assert tasks("task=ocr&task=transcription") == ["ocr", "transcription"]
    assert tasks("task=ocr") == ["ocr"]
    assert len(tasks("")) == 3
    too_many = "&".join(f"task=t{i}" for i in range(21))
    assert client.get(f"/platform/discovery?{too_many}").status_code == 422


def test_the_tasks_with_results_are_counted_and_kept_for_a_few_minutes(client, monkeypatch, clock):
    from service import platform_catalogue
    assert client.get("/platform/discovery/tasks").json() == {"items": []}
    platform_catalogue._ranked_tasks.clear()
    calls = []

    def listed(db, user, **kwargs):
        calls.append((user, kwargs["ranked_only"]))
        return {"items": [{"task": "ocr"}, {"task": "transcription"}, {"task": "ocr"}], "total": 3}

    monkeypatch.setattr(platform_catalogue, "list_evaluations", listed)
    expected = {"items": [{"task": "ocr", "count": 2}, {"task": "transcription", "count": 1}]}
    assert client.get("/platform/discovery/tasks").json() == expected
    assert client.get("/platform/discovery/tasks").json() == expected
    assert calls == [(None, True)]  # built once, for a visitor without an account
    clock.set(clock() + datetime.timedelta(minutes=6))
    client.get("/platform/discovery/tasks")
    assert len(calls) == 2
