"""Gaps: things that all or most AI models get wrong, and offers to help.

Design: arena_frontend ``docs/designs/2026-12-23-improve-ai-together.md``.

- The team writes each gap in its own words. A report's text, reference or
  sender is never public; the public list gives only a count of reports,
  and only from ``MIN_REPORT_COUNT``.
- Gaps are made only from reports sent from ``REPORTS_FROM`` on, when the
  report form started to say that a mistake may be described in the list.
- Links to written material are public only once ``links_checked``; a name
  in ``filled_by`` only once ``filled_by_agreed``, with how and when.
- "Tested again" links the test before and the test after: the same test, or
  two tests of the same exam paper and version. Nothing is typed by hand.
- A translation is public only when a native reader checked it.
- Offers to help need no account. They use the report form's limits and
  are deleted after ``OFFER_DAYS``.
"""
import datetime
import uuid

from fastapi import HTTPException

from models.platform import Evaluation, Gap, GapOffer, MistakeReport
from service import platform_forms as forms

STATUS_ORDER = {"retested": 0, "writing": 1, "confirmed": 2}
MIN_REPORT_COUNT = 3
OFFER_DAYS = 365
REPORTS_FROM = datetime.datetime(2026, 12, 23)
forms.DAILY_TOTAL.setdefault("offer", 200)
forms.PER_SENDER.setdefault("offer", (5, 20))
forms.NOT_SENT.setdefault("offer", "Your message was not sent. Your text is still here. Try again.")
forms.TOO_MANY.setdefault("offer", "Too many messages were sent. Try again later.")


def _when(row):
    return row.updated_at or row.created_at


def public_read(row):
    translations = {lang: {k: v for k, v in value.items() if k != "checked"}
                    for lang, value in (row.translations or {}).items() if value.get("checked")}
    count = len(row.report_refs or [])
    return {
        "reference": row.reference, "title": row.title, "description": row.description, "task": row.task,
        "language": row.language, "tradition": row.tradition, "status": row.status,
        "filled_by": row.filled_by if row.filled_by_agreed else None,
        "links": list(row.links or []) if row.links_checked else [],
        "note": row.note, "test_id": row.test_id,
        "retest_id": row.retest_id if row.status == "retested" else None,
        "source": "test" if row.test_id else "reports",
        "report_count": count if count >= MIN_REPORT_COUNT else None,
        "translations": translations, "updated_at": _when(row),
    }


def admin_read(row, offers=0):
    item = {name: getattr(row, name) for name in (
        "reference", "title", "description", "task", "language", "tradition", "status", "filled_by",
        "filled_by_agreed", "filled_by_consent", "links", "links_checked", "note", "test_id", "retest_id",
        "translations", "report_refs", "created_at", "updated_at")}
    item["offers"] = offers
    return item


def public_list(db):
    rows = db.query(Gap).filter(Gap.status != "draft").all()
    rows.sort(key=lambda row: (STATUS_ORDER[row.status], -_when(row).timestamp()))
    counts = {status: 0 for status in STATUS_ORDER}
    for row in rows:
        counts[row.status] += 1
    return {"items": [public_read(row) for row in rows], "counts": counts, "total": len(rows)}


def _row(db, reference):
    row = db.query(Gap).filter(Gap.reference == reference).first()
    if row is None:
        raise HTTPException(404, "Gap not found.")
    return row


def _evaluation(db, value, label):
    try:
        key = uuid.UUID(value)
    except ValueError:
        raise HTTPException(400, f"{label}: not a test id.")
    row = db.query(Evaluation).filter(Evaluation.id == key).first()
    if row is None:
        raise HTTPException(400, f"{label}: no test with this id.")
    return row


def _check(db, row):
    """The whole gap after a change; raises 400 with a plain reason."""
    if row.filled_by_agreed and not (row.filled_by and row.filled_by_consent):
        raise HTTPException(400, "Write who writes, and how and when they agreed to be named.")
    if not row.filled_by:
        row.filled_by_agreed, row.filled_by_consent = False, None
    if not row.links:
        row.links_checked = False
    before = _evaluation(db, row.test_id, "Test before") if row.test_id else None
    if row.retest_id:
        after = _evaluation(db, row.retest_id, "Test after")
        if before is None:
            raise HTTPException(400, "Add the test before, too.")
        same = before.id == after.id or (
            before.paper_id is not None and before.paper_id == after.paper_id
            and before.paper_version is not None and before.paper_version == after.paper_version)
        if not same:
            raise HTTPException(400, "The test after must be the same test, or use the same exam paper and version.")
    if row.status == "retested" and not (row.test_id and row.retest_id):
        raise HTTPException(400, "\"Tested again\" needs the test before and the test after.")
    refs = list(dict.fromkeys(row.report_refs or []))
    if refs:
        found = {ref: created for ref, created in db.query(MistakeReport.reference, MistakeReport.created_at)
                 .filter(MistakeReport.reference.in_(refs))}
        missing = [ref for ref in refs if ref not in found]
        if missing:
            raise HTTPException(400, f"No report with the reference {', '.join(missing)}.")
        if row.status != "draft" and any(created < REPORTS_FROM for created in found.values()):
            raise HTTPException(400, "A public gap can only use reports sent from 23 December 2026 on.")
    row.report_refs = refs


def _apply(row, body):
    values = body.model_dump(exclude_unset=True, mode="json")
    for name, value in values.items():
        if name in ("title", "description") and value is not None:
            value = value.strip()
        if value is None and name in ("title", "description", "task", "status", "filled_by_agreed", "links_checked"):
            continue
        if value is None and name in ("links", "translations", "report_refs"):
            value = [] if name != "translations" else {}
        setattr(row, name, value)


def create(db, body, admin, now):
    row = Gap(reference=forms._unique_reference(db, Gap, "GAP"), status="draft", links=[], translations={},
              report_refs=[], created_by=admin.id, created_at=now)
    _apply(row, body)
    _check(db, row)
    db.add(row)
    if row.report_refs:
        db.query(MistakeReport).filter(MistakeReport.reference.in_(row.report_refs),
                                       MistakeReport.status.in_(("new", "read"))).update(
            {"status": "kept", "updated_by": admin.id, "updated_at": now}, synchronize_session=False)
    db.commit()
    return admin_read(row)


def update(db, reference, body, admin, now):
    row = _row(db, reference)
    _apply(row, body)
    _check(db, row)
    row.updated_by, row.updated_at = admin.id, now
    db.commit()
    return admin_read(row, _offer_count(db, row))


def delete(db, reference):
    db.delete(_row(db, reference))
    db.commit()


def _offer_count(db, row):
    return db.query(GapOffer).filter(GapOffer.gap_id == row.id).count()


def admin_list(db, now):
    purge_offers(db, now)
    rows = db.query(Gap).order_by(Gap.created_at.desc()).limit(200).all()
    return {"items": [admin_read(row, _offer_count(db, row)) for row in rows], "total": len(rows)}


def forget_report(db, reference):
    """A deleted report leaves every gap; the gap stays."""
    for row in db.query(Gap).all():
        if reference in (row.report_refs or []):
            row.report_refs = [ref for ref in row.report_refs if ref != reference]


# --- Offers to help ---------------------------------------------------------

def purge_offers(db, now):
    db.query(GapOffer).filter(GapOffer.created_at < now - datetime.timedelta(days=OFFER_DAYS)).delete(synchronize_session=False)
    db.commit()


def offer(db, reference, body, user, request, now):
    forms._honeypot("offer", body)
    row = _row(db, reference)
    if row.status == "draft":
        raise HTTPException(404, "Gap not found.")
    forms._check_limits(db, "offer", GapOffer, request, now)
    saved = GapOffer(reference=forms._unique_reference(db, GapOffer, "O"), gap_id=row.id, message=body.message,
                     contact=body.contact, ui_language=body.ui_language, user_id=user.id if user else None,
                     created_at=now)
    db.add(saved)
    db.commit()
    return {"reference": saved.reference, "gap": row.reference, "created_at": saved.created_at}


def offer_read(row, gap_reference):
    return {"reference": row.reference, "gap": gap_reference, "message": row.message, "contact": row.contact,
            "ui_language": row.ui_language, "user_id": row.user_id, "created_at": row.created_at}


def list_offers(db, reference, now):
    purge_offers(db, now)
    row = _row(db, reference)
    offers = db.query(GapOffer).filter(GapOffer.gap_id == row.id).order_by(GapOffer.created_at.desc()).all()
    return {"items": [offer_read(item, row.reference) for item in offers], "total": len(offers)}


def delete_offer(db, reference):
    row = db.query(GapOffer).filter(GapOffer.reference == reference).first()
    if row is None:
        raise HTTPException(404, "Offer not found.")
    db.delete(row)
    db.commit()
