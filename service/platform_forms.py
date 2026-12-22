"""Report an AI mistake, Get help with an evaluation, and card gifts.

Two of these forms need no account, so each has limits that keep one sender,
or a script, from filling the database:

- every field has a maximum length (``schemas.platform``) and a request body
  is at most ``MAX_BODY_BYTES``;
- a hidden field that people never see must stay empty;
- a total per day for everyone, counted in the database: the hard limit;
- a count per sender, kept in Redis under a salted hash of the sender's
  address for one day. A sender can fake the address, so this only slows
  simple abuse; when Redis is not reachable only the total applies.

No network address is stored with a report or a gift.

A gift is paid on an outside payment page (``PLATFORM_DONATION_URL``, by
default the WeBuddhist Stripe payment link). We pass our reference code and
the page language; the donor types the amount there. An administrator marks
the gift received by hand, because we have no access to that account's events.
"""
import datetime
import hashlib
import os
import secrets
from urllib.parse import urlencode, urlsplit, urlunsplit

from fastapi import HTTPException, Request
from sqlalchemy import func

from models.platform import Gift, HelpRequest, MistakeReport
from schemas.platform import safe_url

MAX_BODY_BYTES = 256 * 1024
REFERENCE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

# Totals for everyone, per 24 hours (the hard limit), and per sender.
DAILY_TOTAL = {"report": 300, "gift": 100}
PER_SENDER = {"report": (5, 20), "gift": (5, 10)}  # (per hour, per day)
HELP_PER_ACCOUNT_PER_DAY = 5
OLD_GIFT_DAYS = 30

DEFAULT_DONATION_URL = "https://donate.stripe.com/28E5kv6gpdEu5vx3EkcZa00"
# Stripe's page languages for the site's UI languages. Tibetan has none, so
# the payment page chooses by the browser.
STRIPE_LOCALES = {"en": "en", "zh-Hans": "zh", "zh-Hant": "zh-TW"}

NOT_SENT = {"report": "Your report was not sent. Your text is still here. Try again.",
            "gift": "Your choice was not saved. Try again."}
TOO_MANY = {"report": "Too many reports were sent. Try again later.",
            "gift": "Too many gifts were started. Try again later."}

_SALT = os.getenv("PLATFORM_FORM_SALT") or secrets.token_hex(16)


def reference(prefix: str) -> str:
    """A short code people can read aloud: no 0, O, 1 or I. Stripe accepts it
    as ``client_reference_id`` (letters, digits and dashes)."""
    return prefix + "-" + "".join(secrets.choice(REFERENCE_ALPHABET) for _ in range(8))


async def limit_body(request: Request) -> None:
    """A FastAPI dependency: refuse a request body over ``MAX_BODY_BYTES``."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(413, "This text is too long. Make it shorter and try again.")
    if len(await request.body()) > MAX_BODY_BYTES:
        raise HTTPException(413, "This text is too long. Make it shorter and try again.")


def sender_address(request: Request) -> str:
    """The first address of ``X-Forwarded-For``, else the connection's. The
    host's proxy adds the header; a sender can also write it, so this is only
    used for a best-effort count, never stored."""
    forwarded = request.headers.get("x-forwarded-for", "")
    first = forwarded.split(",")[0].strip()
    if first:
        return first[:100]
    return request.client.host if request.client else "unknown"


def _redis():
    from redis_client import redis_client
    return redis_client.redis_client


def _sender_allowed(kind: str, address: str, now: datetime.datetime) -> bool:
    """Count this sender in Redis; False when a per-sender limit is reached.
    True when Redis cannot be reached: the daily total still applies."""
    per_hour, per_day = PER_SENDER[kind]
    digest = hashlib.sha256(f"{_SALT}:{kind}:{address}".encode()).hexdigest()[:32]
    hour = f"form:{kind}:{digest}:h:{now:%Y%m%d%H}"
    day = f"form:{kind}:{digest}:d:{now:%Y%m%d}"
    try:
        client = _redis()
        pipe = client.pipeline()
        pipe.incr(hour)
        pipe.expire(hour, 3600)
        pipe.incr(day)
        pipe.expire(day, 86400)
        hour_count, _, day_count, _ = pipe.execute()
    except Exception:
        return True
    return int(hour_count) <= per_hour and int(day_count) <= per_day


def _check_limits(db, kind, model, request, now):
    since = now - datetime.timedelta(days=1)
    total = db.query(func.count(model.id)).filter(model.created_at >= since).scalar()
    if total >= DAILY_TOTAL[kind]:
        raise HTTPException(429, TOO_MANY[kind])
    if not _sender_allowed(kind, sender_address(request), now):
        raise HTTPException(429, TOO_MANY[kind])


def _honeypot(kind, body):
    if body.leave_empty:
        raise HTTPException(400, NOT_SENT[kind])


def _unique_reference(db, model, prefix):
    for _ in range(10):
        code = reference(prefix)
        if not db.query(model.id).filter(model.reference == code).first():
            return code
    raise HTTPException(503, "Try again.")


# --- Report an AI mistake --------------------------------------------------

def report_mistake(db, body, user, request, now):
    _honeypot("report", body)
    _check_limits(db, "report", MistakeReport, request, now)
    values = body.model_dump(exclude={"leave_empty", "may_share"})
    row = MistakeReport(**values, reference=_unique_reference(db, MistakeReport, "R"),
                        user_id=user.id if user else None, status="new", created_at=now)
    db.add(row)
    db.commit()
    return {"reference": row.reference, "status": row.status, "created_at": row.created_at,
            "linked_to_account": user is not None}


def report_read(row):
    return {name: getattr(row, name) for name in (
        "reference", "task", "ai_name", "language", "question", "answer", "problem", "source",
        "conversation_url", "email", "ui_language", "user_id", "status", "created_at", "updated_at")}


# --- Get help with an evaluation -------------------------------------------

def request_help(db, body, user, now):
    since = now - datetime.timedelta(days=1)
    sent = db.query(func.count(HelpRequest.id)).filter(HelpRequest.user_id == user.id, HelpRequest.created_at >= since).scalar()
    if sent >= HELP_PER_ACCOUNT_PER_DAY:
        raise HTTPException(429, f"You sent {HELP_PER_ACCOUNT_PER_DAY} requests today. Try again tomorrow.")
    answers = body.model_dump(mode="json", exclude={"plan", "ui_language"})
    row = HelpRequest(reference=_unique_reference(db, HelpRequest, "H"), user_id=user.id, answers=answers,
                      plan=body.plan, ui_language=body.ui_language, status="new", created_at=now)
    db.add(row)
    db.commit()
    return help_read(row, email=user.email)


def help_read(row, *, admin=False, email=None):
    item = {"reference": row.reference, "goal": (row.answers or {}).get("goal"), "status": row.status,
            "team_note": row.team_note, "evaluation_id": row.evaluation_id, "withdrawn": row.withdrawn,
            "created_at": row.created_at, "updated_at": row.updated_at}
    if email is not None:
        item["email"] = email
    if admin:
        item.update(answers=row.answers, plan=row.plan, ui_language=row.ui_language, user_id=row.user_id)
    return item


def my_help_requests(db, user):
    rows = db.query(HelpRequest).filter(HelpRequest.user_id == user.id).order_by(HelpRequest.created_at.desc()).limit(50)
    return {"items": [help_read(row) for row in rows]}


def _help_row(db, ref):
    row = db.query(HelpRequest).filter(HelpRequest.reference == ref).first()
    if row is None:
        raise HTTPException(404, "Request not found.")
    return row


def withdraw_help(db, ref, user, now):
    row = _help_row(db, ref)
    if row.user_id != user.id:
        raise HTTPException(404, "Request not found.")
    if row.status != "closed":
        row.status, row.withdrawn, row.updated_at, row.updated_by = "closed", True, now, user.id
        db.commit()
    return help_read(row)


# --- Card gifts -------------------------------------------------------------

def donation_url():
    """The payment page, or None when card gifts are turned off (an empty
    ``PLATFORM_DONATION_URL``) or the address is not a public https link."""
    value = os.environ.get("PLATFORM_DONATION_URL", DEFAULT_DONATION_URL).strip()
    if not value:
        return None
    try:
        value = safe_url(value)
    except ValueError:
        return None
    return value if urlsplit(value).scheme == "https" else None


def payment_link(base, ref, ui_language):
    parts = urlsplit(base)
    params = {"client_reference_id": ref}
    if STRIPE_LOCALES.get(ui_language or ""):
        params["locale"] = STRIPE_LOCALES[ui_language]
    query = "&".join(filter(None, [parts.query, urlencode(params)]))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def start_gift(db, body, user, request, now):
    base = donation_url()
    if base is None:
        raise HTTPException(503, "Card payment is not available now. Use the offer form on this page.")
    _honeypot("gift", body)
    _check_limits(db, "gift", Gift, request, now)
    values = body.model_dump(exclude={"leave_empty"})
    row = Gift(**values, reference=_unique_reference(db, Gift, "G"), user_id=user.id if user else None,
               status="started", name_approved=False, currency="CAD", created_at=now)
    db.add(row)
    db.commit()
    return {"reference": row.reference, "status": row.status, "payment_url": payment_link(base, row.reference, body.ui_language)}


def gift_read(row):
    return {name: getattr(row, name) for name in (
        "reference", "purpose", "show_name", "display_name", "name_approved", "email", "ui_language",
        "user_id", "status", "amount_received", "currency", "created_at", "updated_at")}


def supporters(db):
    """Names of donors whose gift is received and whose name an administrator
    approved: names only, never an amount, each name once."""
    rows = (db.query(Gift.display_name).filter(Gift.status == "received", Gift.show_name.is_(True),
            Gift.name_approved.is_(True), Gift.display_name.isnot(None))
            .order_by(Gift.updated_at.desc().nullslast(), Gift.created_at.desc()).limit(200))
    seen, names = set(), []
    for (name,) in rows:
        key = name.strip().casefold()
        if key and key not in seen:
            seen.add(key)
            names.append({"name": name.strip()})
    return names


# --- Community inbox (administrators) ---------------------------------------

def inbox_summary(db, now):
    old = now - datetime.timedelta(days=OLD_GIFT_DAYS)
    reports = db.query(func.count(MistakeReport.id)).filter(MistakeReport.status == "new").scalar()
    help_requests = db.query(func.count(HelpRequest.id)).filter(HelpRequest.status == "new").scalar()
    gifts = db.query(func.count(Gift.id)).filter(Gift.status == "started", Gift.created_at >= old).scalar()
    return {"reports": reports, "help_requests": help_requests, "gifts": gifts, "total": reports + help_requests + gifts}


def _page(query, model, offset, limit):
    total = query.count()
    rows = query.order_by(model.created_at.desc()).offset(offset).limit(limit).all()
    return total, rows


def list_reports(db, status, offset, limit):
    query = db.query(MistakeReport)
    if status:
        query = query.filter(MistakeReport.status == status)
    total, rows = _page(query, MistakeReport, offset, limit)
    return {"items": [report_read(row) for row in rows], "total": total}


def list_help(db, status, offset, limit):
    query = db.query(HelpRequest)
    if status:
        query = query.filter(HelpRequest.status == status)
    total, rows = _page(query, HelpRequest, offset, limit)
    return {"items": [help_read(row, admin=True) for row in rows], "total": total}


def list_gifts(db, status, show_old, offset, limit, now):
    query = db.query(Gift)
    if status:
        query = query.filter(Gift.status == status)
    if not show_old:
        old = now - datetime.timedelta(days=OLD_GIFT_DAYS)
        query = query.filter((Gift.status != "started") | (Gift.created_at >= old))
    total, rows = _page(query, Gift, offset, limit)
    return {"items": [gift_read(row) for row in rows], "total": total}


def _row(db, model, ref, label):
    row = db.query(model).filter(model.reference == ref).first()
    if row is None:
        raise HTTPException(404, f"{label} not found.")
    return row


def update_report(db, ref, body, admin, now):
    row = _row(db, MistakeReport, ref, "Report")
    row.status, row.updated_by, row.updated_at = body.status, admin.id, now
    db.commit()
    return report_read(row)


def delete_report(db, ref):
    from service.platform_gaps import forget_report
    row = _row(db, MistakeReport, ref, "Report")
    forget_report(db, ref)
    db.delete(row)
    db.commit()


def update_help(db, ref, body, admin, now):
    row = _row(db, HelpRequest, ref, "Request")
    values = body.model_dump(exclude_unset=True)
    for name in ("team_note", "evaluation_id"):
        if name in values:
            value = (values[name] or "").strip()
            setattr(row, name, value or None)
    if values.get("status"):
        row.status = values["status"]
    row.updated_by, row.updated_at = admin.id, now
    db.commit()
    return help_read(row, admin=True)


def update_gift(db, ref, body, admin, now):
    row = _row(db, Gift, ref, "Gift")
    values = body.model_dump(exclude_unset=True)
    if values.get("status"):
        row.status = values["status"]
    if "amount_received" in values:
        row.amount_received = values["amount_received"]
    if "display_name" in values:
        name = (values["display_name"] or "").strip()
        row.display_name = name or None
    if "show_name" in values and values["show_name"] is not None:
        row.show_name = values["show_name"]
    if "name_approved" in values and values["name_approved"] is not None:
        row.name_approved = values["name_approved"]
    if not row.show_name or not row.display_name:
        row.name_approved = False
    row.updated_by, row.updated_at = admin.id, now
    db.commit()
    return gift_read(row)
