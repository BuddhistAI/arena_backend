"""Authenticated Studio funding and separate staff operations."""
import uuid
from decimal import Decimal
from models.funding import TeamBudget, PredictionJob
from typing import Annotated, Literal
import requests
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session
from fastapi import Query
from auth import authenticate, require_signed_in_admin
from database import get_db
from models import Evaluation, User
from models.funding import Account, Allocation, Charge, Credential, Policy
from service import funding as funds, platform_catalogue as catalogue, studio_providers as routes

router = APIRouter(prefix="/funding")
DB = Annotated[Session, Depends(get_db)]
Actor = Annotated[User, Depends(authenticate)]
Admin = Annotated[User, Depends(require_signed_in_admin)]
Money = Annotated[float, Field(ge=0, le=1000000, allow_inf_nan=False)]
Price = Annotated[float, Field(gt=0, le=10000, allow_inf_nan=False)]
Count = Annotated[int, Field(ge=0, le=1000000, strict=True)]
Models = Annotated[list[Annotated[str, Field(min_length=1, max_length=180)]], Field(max_length=200)]


class Limits(BaseModel):
    allowance: Count = 20
    daily: Count
    monthly_usd: Money
    user_usd: Money
    evaluation_usd: Money
    input_price: Price
    output_price: Price
    models: Models


class Plan(BaseModel):
    source: Literal["credits", "personal", "sponsored"]
    budget: Money = 0


class Grant(BaseModel):
    target: Literal["user", "evaluation", "team"]
    identifier: str = Field(min_length=1, max_length=200)
    members: list[str] = Field(default_factory=list, max_length=100)
    credits: Count
    usd: Money = 0


def masks(db, owner):
    return [{"name": provider.name, "endpoint": provider.base_url.split("/")[2],
             "key": mask(db, owner, provider), "models": [m.id for m in provider.models]}
            for provider in routes.providers() if provider.base_url.startswith("https://") and "@" not in provider.base_url]


def mask(db, owner, provider=None):
    key = db.get(Credential, routes.key_scope(owner, provider))
    return "••••" + key.suffix if key and key.suffix else None


@router.get("")
def summary(db: DB, actor: Actor):
    policy = db.get(Policy, 1)
    limits = policy.limits if policy else {}
    row = funds.account(db, actor.id, limits.get("allowance", 20))
    history = db.query(Charge).filter(Charge.owner_id == actor.id, Charge.state != "released")
    used, _ = funds.totals(history.filter_by(source="credits"))
    result = dict(remaining=max(0, row.allowance - used), requested=row.requested,
                  key=mask(db, actor.id), providers=masks(db, actor.id), models=limits.get("models", []),
                  active=bool(policy), favorites=row.favorites, usage={
                      source: funds.totals(history.filter_by(source=source))[1] + funds.ai_total(db, source=source, owner=actor.id)
                      for source in ("personal", "credits", "sponsored")})
    db.commit()
    return result


@router.put("/favorites")
def favorites(db: DB, actor: Actor, body: Models):
    summary(db, actor)
    db.get(Account, actor.id).favorites = list(dict.fromkeys(body))
    db.commit()
    return {"saved": True}


@router.post("/request")
def request_credits(db: DB, actor: Actor):
    summary(db, actor)
    db.get(Account, actor.id).requested = True
    db.commit()
    return {"requested": True}


def check_key(value):
    try:
        response = requests.get("https://openrouter.ai/api/v1/key",
                                headers={"Authorization": "Bearer " + value},
                                allow_redirects=False, timeout=8)
        if response.status_code == 200 and isinstance(response.json().get("data"), dict):
            return {"valid": True}
    except (requests.RequestException, ValueError, AttributeError):
        pass
    raise HTTPException(422, "OpenRouter key verification failed.")


@router.post("/key/{action}")
def change_key(action: Literal["save", "test", "revoke"],
               db: DB, actor: Actor, platform: bool = False, provider: str = "", body: dict | None = None):
    if platform and actor.role != "admin":
        raise HTTPException(403, "Administrator access required.")
    owner = None if platform else actor.id
    adapter = routes.lookup(provider) if provider else None
    if action == "test" and adapter:
        raise HTTPException(422, "This provider verifies credentials on the first authorized request.")
    if action == "test":
        key = funds.credential(db, funds.scope_for(owner))
        return check_key(funds.decrypt(key))
    value = None
    if action == "save":
        value = (body or {}).get("key")
        if not isinstance(value, str) or not 12 <= len(value) <= 512 or not value.isascii() or not value.isprintable():
            raise HTTPException(422, "Invalid key.")
        if not adapter:
            check_key(value)
        elif value.startswith("sk-or-"):
            raise HTTPException(422, "Use the OpenRouter field for an OpenRouter key.")
    funds.save_key(db, owner, value, adapter)
    return {"key": mask(db, owner, adapter)}


def owned(db, identifier, actor):
    """The actor's evaluation, by its Studio id: a UUID, or ``arena:<uuid>``
    for an Arena Challenge made outside Studio. The latter has no platform
    record until ``catalogue.stored`` adopts it."""
    evaluation = catalogue.lookup(db, identifier, actor)
    if evaluation.owner_id != actor.id:
        raise HTTPException(404, "Evaluation not found.")
    return evaluation


@router.get("/evaluation/{identifier}")
def read_plan(identifier: str, db: DB, actor: Actor):
    return plan_of(db, owned(db, identifier, actor), actor)


def plan_of(db, evaluation, actor):
    identifier = evaluation.id
    row = db.get(Allocation, identifier)
    policy = db.get(Policy, 1)
    history = db.query(Charge).filter(Charge.evaluation_id == identifier, Charge.state != "released")
    used, spent = funds.totals(history.filter_by(source="sponsored"))
    return dict(teams=[dict(name=t.name, credits=t.credits, usd=t.usd) for t in db.query(TeamBudget) if actor.id in t.members],
                source=row.source if row else "credits", budget=row.budget if row else 0,
                remaining=(row.sponsored if row else 0) - used,
                sponsored_usd=(row.sponsor_budget if row else 0) - spent - funds.ai_total(db, evaluation=identifier, source="sponsored"),
                personal_spent=funds.totals(history.filter_by(source="personal"))[1] + funds.ai_total(db, evaluation=identifier, source="personal"),
                credits_usd=(policy.limits["evaluation_usd"] if policy else 0) - float(funds.totals(history.filter_by(source="credits"))[1] + funds.ai_total(db, evaluation=identifier, source="credits")))


@router.put("/evaluation/{identifier}")
def set_plan(identifier: str, body: Plan, db: DB, actor: Actor):
    if not db.get(Policy, 1, with_for_update=True) and body.source != "personal":
        raise HTTPException(409, "Staff have not enabled funding.")
    evaluation = owned(db, identifier, actor)
    row = db.get(Allocation, evaluation.id)
    if body.source == "personal":
        if not mask(db, actor.id) and not any(item["key"] for item in masks(db, actor.id)):
            raise HTTPException(409, "Add a provider key first.")
        if not body.budget:
            raise HTTPException(422, "Set a personal spending limit.")
    if body.source == "sponsored" and not (row and (row.sponsored or row.sponsor_budget)):
        raise HTTPException(403, "No sponsorship allocated.")
    evaluation = catalogue.stored(db, evaluation)
    row = row or Allocation(evaluation_id=evaluation.id)
    row.source, row.budget = body.source, body.budget
    db.add(row)
    db.commit()
    return plan_of(db, evaluation, actor)


IN_HOUSE = "In-house"


class AccessChange(BaseModel, extra="forbid"):
    user_id: str = Field(min_length=1, max_length=512)
    action: Literal["promote", "demote", "block", "unblock", "grant", "revoke"]


@router.get("/admin/users")
def directory(db: DB, admin: Admin, q: str = Query("", max_length=150),
              offset: int = Query(0, ge=0)):
    query = db.query(User)
    if term := q.strip():
        query = query.filter(or_(*(field.icontains(term, autoescape=True) for field in
                                  (User.username, User.email, User.first_name, User.last_name, User.id))))
    team = db.get(TeamBudget, IN_HOUSE)
    members = set(team.members) if team else set()
    users = query.order_by(User.username, User.id).offset(offset).limit(20)
    return dict(total=query.count(), credits=team.credits if team else 0,
                usd=team.usd if team else 0, member_count=len(members),
                items=[dict(id=u.id, username=u.username, email=u.email, role=u.role,
                            is_self=u.id == admin.id, in_house=u.id in members) for u in users])


@router.post("/admin/users")
def change_access(body: AccessChange, db: DB, admin: Admin):
    # Serialize with grants and transfers. Recheck both roles under locks in
    # stable order so two admins cannot simultaneously remove each other.
    db.get(Policy, 1, with_for_update=True)
    users = {u.id: u for u in db.query(User).filter(User.id.in_([admin.id, body.user_id]))
             .order_by(User.id).populate_existing().with_for_update()}
    if admin.id not in users or users[admin.id].role != "admin":
        raise HTTPException(403, "Staff access required.")
    user = users.get(body.user_id)
    if not user:
        raise HTTPException(404, "User not found.")
    action = body.action
    if user.id == admin.id and action not in ("grant", "revoke"):
        raise HTTPException(409, "You cannot change your own role or block yourself.")
    if action in ("grant", "revoke"):
        if user.role == "blocked":
            raise HTTPException(409, "Unblock the account first.")
        team = db.get(TeamBudget, IN_HOUSE, with_for_update=True)
        if not team:
            if not db.get(Policy, 1):
                raise HTTPException(409, "Configure funding limits first.")
            team = TeamBudget(name=IN_HOUSE, members=[], credits=0, usd=Decimal(0))
            db.add(team)
        members = set(team.members)
        if action == "grant":
            members.add(user.id)
        else:
            members.discard(user.id)
        team.members = sorted(members)
    else:
        transitions = {("user", "promote"): "admin", ("admin", "demote"): "user",
                       ("user", "block"): "blocked", ("admin", "block"): "blocked",
                       ("blocked", "unblock"): "user"}
        role = transitions.get((user.role, action))
        if not role:
            raise HTTPException(409, "Role changed. Refresh the directory.")
        user.role = role
        if role == "blocked":
            for team in db.query(TeamBudget).order_by(TeamBudget.name).with_for_update():
                if user.id in team.members:
                    team.members = [uid for uid in team.members if uid != user.id]
    db.commit()
    return {"saved": True}


@router.get("/admin")
def administration(db: DB, admin: Admin):
    policy = db.get(Policy, 1)
    return dict(teams=[dict(name=t.name, members=t.members, credits=t.credits, usd=t.usd) for t in db.query(TeamBudget)],
                limits=policy.limits if policy else None, key=mask(db, None), providers=masks(db, None),
                usage=funds.totals(funds.sponsored(db))[1] + funds.ai_total(db),
                requests=[r.user_id for r in db.query(Account).filter_by(requested=True)],
                predictions=[r.id for r in db.query(PredictionJob).filter_by(state="uncertain")],
                uncertain=[r.battle_id for r in db.query(Charge).filter_by(state="uncertain")])


@router.put("/admin")
def configure(body: Limits, db: DB, admin: Admin):
    policy = db.get(Policy, 1, with_for_update=True) or Policy(id=1)
    policy.limits = body.model_dump()
    db.add(policy)
    db.commit()
    return {"active": True}


@router.post("/admin/grants")
def grant(body: Grant, db: DB, admin: Admin):
    policy = db.get(Policy, 1, with_for_update=True)
    if not policy:
        raise HTTPException(409, "Configure limits first.")
    if body.target == "team":
        row = db.get(TeamBudget, body.identifier, with_for_update=True)
        members = sorted(set(body.members))
        if body.identifier == IN_HOUSE:
            if members:
                raise HTTPException(422, "Manage In-house membership in Users and access.")
            members = row.members if row else []
        elif not members or db.query(User).filter(User.id.in_(members), User.role != "blocked").count() != len(members):
            raise HTTPException(422, "Supply the complete list of registered team member IDs.")
        row = row or TeamBudget(name=body.identifier, credits=0, usd=Decimal(0))
        row.members = members
        row.credits += body.credits
        row.usd += Decimal(str(body.usd))
        db.add(row)
    elif body.target == "user":
        row = funds.account(db, body.identifier, policy.limits["allowance"])
        row.allowance += body.credits
        row.requested = False
    else:
        try:
            identifier = uuid.UUID(body.identifier)
        except ValueError:
            raise HTTPException(422, "Invalid evaluation ID.") from None
        if not db.get(Evaluation, identifier):
            raise HTTPException(404, "Evaluation not found.")
        row = db.get(Allocation, identifier) or Allocation(evaluation_id=identifier)
        row.sponsored = (row.sponsored or 0) + body.credits
        row.sponsor_budget = (row.sponsor_budget or 0) + Decimal(str(body.usd))
        if row.source != "personal":
            row.source = "sponsored"
        db.add(row)
    db.commit()
    return {"granted": True}


class Settlement(BaseModel):
    billed_usd: Money


@router.post("/admin/settle/{identifier}")
def reconcile(identifier: uuid.UUID, body: Settlement, db: DB, admin: Admin):
    """Use verified provider totals only. Never reissue a timed-out call."""

    from models import Battle
    db.get(Policy, 1, with_for_update=True)
    charge = db.get(Charge, identifier, with_for_update=True)
    if not charge or charge.state != "uncertain":
        raise HTTPException(409, "No unresolved reservation for this battle.")
    battle = db.get(Battle, identifier)
    actual = Decimal(str(body.billed_usd))
    if actual < (battle.cost_usd_a or 0) + (battle.cost_usd_b or 0):
        raise HTTPException(422, "Total cannot be below known charges.")
    charge.amount = actual
    charge.state = "settled" if actual else "released"
    charge.caps = dict(charge.caps, reconciled_by=admin.id)
    db.commit()
    return {"settled": True}


class Transfer(BaseModel):
    team: str
    credits: Count
    usd: Money


@router.post("/evaluation/{identifier}/transfer")
def allocate(identifier: str, body: Transfer, db: DB, actor: Actor):
    evaluation = owned(db, identifier, actor)
    db.get(Policy, 1, with_for_update=True)
    team = db.get(TeamBudget, body.team, with_for_update=True)
    if not team or actor.id not in team.members:
        raise HTTPException(403, "Membership required.")
    usd = Decimal(str(body.usd))
    if team.credits < body.credits or team.usd < usd:
        raise HTTPException(402, "Insufficient team allocation.")
    team.credits -= body.credits
    team.usd -= usd
    evaluation = catalogue.stored(db, evaluation)
    plan = db.get(Allocation, evaluation.id, with_for_update=True) or Allocation(evaluation_id=evaluation.id)
    plan.sponsored = (plan.sponsored or 0) + body.credits
    plan.sponsor_budget = (plan.sponsor_budget or 0) + usd
    db.add(plan)
    db.commit()
    return plan_of(db, evaluation, actor)


@router.post("/admin/predictions/{identifier}/settle")
def reconcile_predictions(identifier: uuid.UUID, body: Settlement, db: DB, admin: Admin):
    db.get(Policy, 1, with_for_update=True)
    job = db.get(PredictionJob, identifier, with_for_update=True)
    if not job or job.state != "uncertain":
        raise HTTPException(409, "No unresolved prediction reservation.")
    amount = Decimal(str(body.billed_usd))
    if amount < job.spent:
        raise HTTPException(422, "Amount is below confirmed usage.")
    job.amount = job.spent = amount
    job.settings = dict(job.settings, reconciled_by=admin.id)
    job.state = "failed"
    db.commit()
    return {"settled": True}
