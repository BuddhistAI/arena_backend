"""Gaps (what AI gets wrong) and offers to help (``service.platform_gaps``)."""
import datetime
import re

import pytest

from test_platform import draft, provider  # noqa: F401
from test_platform_forms import REPORT, report

AFTER = datetime.datetime(2026, 12, 24, 9, 0)
GAP = dict(title="AI confuses Lamdre with Lamrim", description="Asked about the Lamdre of the Sakya tradition, most AIs explain the Lamrim instead.",
           task="knowledge", language="English", tradition="Sakya")


@pytest.fixture
def late(clock):
    clock.set(AFTER)
    return clock


def make_gap(client, admin_headers, **changes):
    response = client.post("/platform/admin/gaps", json={**GAP, **changes}, headers=admin_headers)
    assert response.status_code == 201, response.text
    return response.json()


def patch(client, admin_headers, ref, **changes):
    return client.patch(f"/platform/admin/gaps/{ref}", json=changes, headers=admin_headers)


def test_only_admins_write_gaps_and_drafts_stay_private(client, user_headers, admin_headers, late):
    assert client.post("/platform/admin/gaps", json=GAP).status_code == 401
    assert client.post("/platform/admin/gaps", json=GAP, headers=user_headers).status_code == 403
    gap = make_gap(client, admin_headers)
    assert re.fullmatch(r"GAP-[A-HJ-NP-Z2-9]{8}", gap["reference"]) and gap["status"] == "draft"
    assert client.get("/platform/gaps").json() == {"items": [], "counts": {"retested": 0, "writing": 0, "confirmed": 0}, "total": 0}

    assert patch(client, admin_headers, gap["reference"], status="confirmed").status_code == 200
    listed = client.get("/platform/gaps").json()
    assert listed["total"] == 1 and listed["counts"]["confirmed"] == 1
    item = listed["items"][0]
    assert item["title"] == GAP["title"] and item["source"] == "reports" and item["report_count"] is None
    assert "report_refs" not in item and "filled_by_consent" not in item


def test_reports_stay_private_and_are_counted_only_from_three(client, admin_headers, late):
    refs = [report(client).json()["reference"] for _ in range(2)]
    gap = make_gap(client, admin_headers, report_refs=refs, status="confirmed")
    statuses = {item["reference"]: item["status"] for item in client.get("/platform/admin/mistake-reports", headers=admin_headers).json()["items"]}
    assert set(statuses.values()) == {"kept"}
    public = client.get("/platform/gaps").text
    assert all(ref not in public for ref in refs) and REPORT["answer"] not in public
    assert client.get("/platform/gaps").json()["items"][0]["report_count"] is None

    refs.append(report(client).json()["reference"])
    assert patch(client, admin_headers, gap["reference"], report_refs=refs).status_code == 200
    assert client.get("/platform/gaps").json()["items"][0]["report_count"] == 3

    # A deleted report leaves the gap; the gap stays.
    assert client.delete(f"/platform/admin/mistake-reports/{refs[0]}", headers=admin_headers).status_code == 204
    assert client.get("/platform/admin/gaps", headers=admin_headers).json()["items"][0]["report_refs"] == refs[1:]


def test_older_reports_cannot_make_a_public_gap(client, admin_headers, clock):
    old = report(client).json()["reference"]  # 26 November 2026
    clock.set(AFTER)
    gap = make_gap(client, admin_headers, report_refs=[old])
    response = patch(client, admin_headers, gap["reference"], status="confirmed")
    assert response.status_code == 400 and "23 December" in response.text
    assert patch(client, admin_headers, gap["reference"], report_refs=["R-NOPE2345"]).status_code == 400


def test_names_and_links_go_out_only_when_agreed_and_checked(client, admin_headers, late):
    gap = make_gap(client, admin_headers, status="writing", filled_by="Sakya scholars",
                   links=[{"label": "Lamdre (Wikipedia)", "url": "https://en.wikipedia.org/wiki/Lamdre"}])
    item = client.get("/platform/gaps").json()["items"][0]
    assert item["filled_by"] is None and item["links"] == []

    assert patch(client, admin_headers, gap["reference"], filled_by_agreed=True).status_code == 400
    assert patch(client, admin_headers, gap["reference"], filled_by_agreed=True, filled_by_consent="Help offer O-ABCD2345, 24 Dec 2026", links_checked=True).status_code == 200
    item = client.get("/platform/gaps").json()["items"][0]
    assert item["filled_by"] == "Sakya scholars" and item["links"][0]["url"].startswith("https://")

    bad = patch(client, admin_headers, gap["reference"], links=[{"label": "x", "url": "http://example.org"}])
    assert bad.status_code == 422


def test_translations_are_public_only_when_checked(client, admin_headers, late):
    gap = make_gap(client, admin_headers, status="confirmed",
                   translations={"bo": {"title": "བོད་", "description": "བོད་ཡིག", "checked": False}})
    assert client.get("/platform/gaps").json()["items"][0]["translations"] == {}
    patch(client, admin_headers, gap["reference"], translations={"bo": {"title": "བོད་", "description": "བོད་ཡིག", "checked": True}})
    assert client.get("/platform/gaps").json()["items"][0]["translations"]["bo"]["title"] == "བོད་"


def test_tested_again_needs_the_same_test_or_paper_version(client, admin_headers, user_headers, provider, late):  # noqa: F811
    first = draft(client, user_headers)
    other = draft(client, user_headers, name="Other questions")
    gap = make_gap(client, admin_headers, status="confirmed", test_id=first["id"])
    assert client.get("/platform/gaps").json()["items"][0]["source"] == "test"

    assert patch(client, admin_headers, gap["reference"], status="retested").status_code == 400
    assert patch(client, admin_headers, gap["reference"], retest_id=other["id"], status="retested").status_code == 400
    assert patch(client, admin_headers, gap["reference"], test_id="not-a-test").status_code == 400
    response = patch(client, admin_headers, gap["reference"], retest_id=first["id"], status="retested", note="Before: most AIs explained the Lamrim. After: see the test.")
    assert response.status_code == 200, response.text
    item = client.get("/platform/gaps").json()["items"][0]
    assert item["status"] == "retested" and item["retest_id"] == first["id"]


def test_public_order_is_tested_again_then_writing_then_confirmed(client, admin_headers, late):
    make_gap(client, admin_headers, title="C", status="confirmed")
    make_gap(client, admin_headers, title="W", status="writing")
    assert [item["title"] for item in client.get("/platform/gaps").json()["items"]] == ["W", "C"]


def test_anyone_can_offer_help_and_only_admins_read_it(client, admin_headers, user_headers, late):
    gap = make_gap(client, admin_headers, status="confirmed")
    url = f"/platform/gaps/{gap['reference']}/offers"
    assert client.post(url, json={"message": "I teach Lamdre.", "contact": "me@example.org"}).status_code == 422
    sent = client.post(url, json={"message": "I teach Lamdre.", "contact": "me@example.org", "keep_contact": True})
    assert sent.status_code == 201, sent.text
    assert re.fullmatch(r"O-[A-HJ-NP-Z2-9]{8}", sent.json()["reference"])
    assert client.post(url, json={"message": "x", "leave_empty": "bot"}).status_code == 400

    assert client.get(f"/platform/admin/gaps/{gap['reference']}/offers", headers=user_headers).status_code == 403
    offers = client.get(f"/platform/admin/gaps/{gap['reference']}/offers", headers=admin_headers).json()
    assert offers["total"] == 1 and offers["items"][0]["contact"] == "me@example.org"
    assert client.get("/platform/admin/gaps", headers=admin_headers).json()["items"][0]["offers"] == 1
    assert "me@example.org" not in client.get("/platform/gaps").text


def test_offers_to_a_draft_are_refused_and_old_offers_are_deleted(client, admin_headers, late):
    gap = make_gap(client, admin_headers)
    assert client.post(f"/platform/gaps/{gap['reference']}/offers", json={"message": "Hello"}).status_code == 404
    patch(client, admin_headers, gap["reference"], status="confirmed")
    assert client.post(f"/platform/gaps/{gap['reference']}/offers", json={"message": "Hello"}).status_code == 201
    late.set(AFTER + datetime.timedelta(days=366))
    assert client.get(f"/platform/admin/gaps/{gap['reference']}/offers", headers=admin_headers).json()["total"] == 0
