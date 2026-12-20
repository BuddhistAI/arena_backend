"""Report an AI mistake, Get help with an evaluation, card gifts, and the
Community inbox where administrators read them. See ``service.platform_forms``."""
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from auth import authenticate, get_optional_user, require_signed_in_admin
from database import get_db
from models import User
from ports.clock import Clock, get_clock
from schemas.platform import (GiftCreate, GiftUpdate, HelpRequestCreate, HelpRequestUpdate,
                              MistakeReportCreate, MistakeReportUpdate)
from service import platform_forms as forms

router = APIRouter()
DB = Annotated[Session, Depends(get_db)]
Viewer = Annotated[Optional[User], Depends(get_optional_user)]
Actor = Annotated[User, Depends(authenticate)]
Admin = Annotated[User, Depends(require_signed_in_admin)]
Now = Annotated[Clock, Depends(get_clock)]
PAGE = 20


@router.post("/mistake-reports", status_code=201, dependencies=[Depends(forms.limit_body)])
def report_mistake(body: MistakeReportCreate, request: Request, db: DB, user: Viewer, clock: Now):
    """Report an AI mistake. No account is needed. Only administrators read it."""
    return forms.report_mistake(db, body, user, request, clock())


@router.post("/help-requests", status_code=201, dependencies=[Depends(forms.limit_body)])
def request_help(body: HelpRequestCreate, db: DB, user: Actor, clock: Now):
    """Ask the BuddhistAI team for help with an evaluation."""
    return forms.request_help(db, body, user, clock())


@router.get("/help-requests/mine")
def my_help_requests(db: DB, user: Actor):
    return forms.my_help_requests(db, user)


@router.post("/help-requests/{reference}/withdraw")
def withdraw_help_request(reference: str, db: DB, user: Actor, clock: Now):
    return forms.withdraw_help(db, reference, user, clock())


@router.post("/support/gifts", status_code=201, dependencies=[Depends(forms.limit_body)])
def start_gift(body: GiftCreate, request: Request, db: DB, user: Viewer, clock: Now):
    """Save a donor's wish and name choice and give the payment page with our
    reference. No money moves here; an administrator confirms the payment."""
    return forms.start_gift(db, body, user, request, clock())


@router.get("/admin/inbox/summary")
def inbox_summary(db: DB, _admin: Admin, clock: Now):
    return forms.inbox_summary(db, clock())


@router.get("/admin/mistake-reports")
def list_reports(db: DB, _admin: Admin, status: Optional[Literal["new", "read", "kept", "not_usable"]] = None,
                 offset: int = Query(0, ge=0), limit: int = Query(PAGE, ge=1, le=100)):
    return forms.list_reports(db, status, offset, limit)


@router.patch("/admin/mistake-reports/{reference}")
def update_report(reference: str, body: MistakeReportUpdate, db: DB, admin: Admin, clock: Now):
    return forms.update_report(db, reference, body, admin, clock())


@router.delete("/admin/mistake-reports/{reference}", status_code=204)
def delete_report(reference: str, db: DB, _admin: Admin):
    forms.delete_report(db, reference)
    return Response(status_code=204)


@router.get("/admin/help-requests")
def list_help_requests(db: DB, _admin: Admin, status: Optional[Literal["new", "in_contact", "plan_agreed", "closed"]] = None,
                       offset: int = Query(0, ge=0), limit: int = Query(PAGE, ge=1, le=100)):
    return forms.list_help(db, status, offset, limit)


@router.patch("/admin/help-requests/{reference}")
def update_help_request(reference: str, body: HelpRequestUpdate, db: DB, admin: Admin, clock: Now):
    return forms.update_help(db, reference, body, admin, clock())


@router.get("/admin/gifts")
def list_gifts(db: DB, _admin: Admin, clock: Now, status: Optional[Literal["started", "received", "not_received"]] = None,
               old: bool = Query(False, description="Also show gifts still 'started' after 30 days."),
               offset: int = Query(0, ge=0), limit: int = Query(PAGE, ge=1, le=100)):
    return forms.list_gifts(db, status, old, offset, limit, clock())


@router.patch("/admin/gifts/{reference}")
def update_gift(reference: str, body: GiftUpdate, db: DB, admin: Admin, clock: Now):
    return forms.update_gift(db, reference, body, admin, clock())
