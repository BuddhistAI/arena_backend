"""Personal head-to-head studies. Only the owner can see or judge them."""
import secrets
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from auth import authenticate
from database import get_db
from models import PersonalAI, PrivateComparison, User
from ports.model_gateway import GENERATION_SETTINGS, OPENROUTER, ModelGatewayError, get_model_gateway_lazily
from service import arena_model_pool, funding, studio_providers

DB = Annotated[Session, Depends(get_db)]
Actor = Annotated[User, Depends(authenticate)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


def private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/personal", dependencies=[Depends(private)])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Profile(Input):
    name: Name
    base_model: str = Field(default="", max_length=180)
    notes: str = Field(default="", max_length=2000)


class Passage(Input):
    source: Text
    personal: Text
    raw: Text | None = None


class Study(Input):
    profile_id: Name
    model: Name
    prompt: str = Field(min_length=1, max_length=2000)
    passages: list[Passage] = Field(min_length=1, max_length=100)


class Vote(Input):
    choice: Literal["a", "b", "tie", "neither"]


def owned(db, actor, table, identifier, *, lock=False):
    query = db.query(table).filter_by(owner_id=actor.id, id=identifier)
    row = (query.populate_existing().with_for_update() if lock else query).first()
    if row is None:
        raise HTTPException(404, "Private record not found.")
    return row


def profile_view(row):
    return dict(id=row.id, name=row.name, base_model=row.base_model, notes=row.notes)


@router.get("")
def library(db: DB, actor: Actor):
    profiles = db.query(PersonalAI).filter_by(owner_id=actor.id).order_by(PersonalAI.name)
    # Do not load prior manuscripts or answers when opening Studio.
    studies = db.query(PrivateComparison.id, PrivateComparison.created_at, PrivateComparison.setup).filter(
        PrivateComparison.owner_id == actor.id).order_by(PrivateComparison.created_at.desc())
    return dict(profiles=[profile_view(row) for row in profiles],
                studies=[dict(id=row.id, created_at=row.created_at, **row.setup) for row in studies])


@router.post("/profiles")
def add_profile(body: Profile, db: DB, actor: Actor):
    row = PersonalAI(id=uuid.uuid4().hex, owner_id=actor.id, **body.model_dump())
    db.add(row)
    db.commit()
    return profile_view(row)


@router.put("/profiles/{identifier}")
def edit_profile(identifier: str, body: Profile, db: DB, actor: Actor):
    row = owned(db, actor, PersonalAI, identifier, lock=True)
    row.name, row.base_model, row.notes = body.name, body.base_model, body.notes
    db.commit()
    return profile_view(row)


@router.delete("/profiles/{identifier}")
def remove_profile(identifier: str, db: DB, actor: Actor):
    db.delete(owned(db, actor, PersonalAI, identifier, lock=True))
    db.commit()
    return {"deleted": True}


def view(row):
    result = dict(id=row.id, created_at=row.created_at, **row.setup)
    if result["reviewed"] == result["total"]:
        outcomes = [p["outcome"] for p in row.passages]
        result["scores"] = {k: outcomes.count(k) for k in ("personal", "raw", "tie", "neither")}
        result["results"] = [{key: p.get(key) for key in ("source", "personal", "raw", "outcome", "cost", "served_model")}
                             for p in row.passages]
    else:
        p = row.passages[result["reviewed"]]
        result["current"] = dict(source=p["source"], busy=bool(p.get("claim")))
        if p["raw"]:
            a, b = (p["personal"], p["raw"]) if p["personal_first"] else (p["raw"], p["personal"])
            result["current"].update(a=a, b=b)

    return result


@router.post("/comparisons")
def create(body: Study, db: DB, actor: Actor, gateway=Depends(get_model_gateway_lazily)):
    profile = owned(db, actor, PersonalAI, body.profile_id)
    manual = body.passages[0].raw is not None
    if any((p.raw is not None) != manual for p in body.passages):
        raise HTTPException(422, "Provide one baseline response for every passage or leave all blank.")
    setup = dict(total=len(body.passages), reviewed=0, profile_id=profile.id, name=profile.name, base_model=profile.base_model,
                 model=body.model, prompt=body.prompt, manual=manual)
    if not manual:
        studio_providers.pin(db, actor.id, [body.model])
        try:
            catalogue = funding.catalogue(db, actor, gateway())
            model = arena_model_pool.offered_by_id(catalogue, [body.model])[body.model]
        except arena_model_pool.ModelNotOffered:
            raise HTTPException(422, "Choose an available text model.") from None
        except ModelGatewayError:
            raise HTTPException(502, "Model catalogue unavailable.") from None
        if min(model.prompt_price, model.completion_price) < 0:
            raise HTTPException(422, "Choose a model with fixed token rates.")
        setup.update(provider=model.provider, input_rate=str(model.prompt_price),
                     output_rate=str(model.completion_price))
    row = PrivateComparison(id=uuid.uuid4().hex, owner_id=actor.id, created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                            setup=setup, passages=[dict(**p.model_dump(), personal_first=bool(secrets.randbits(1)))
                                                   for p in body.passages])
    db.add(row)
    db.commit()
    return view(row)


@router.get("/comparisons/{identifier}")
def read(identifier: str, db: DB, actor: Actor):
    return view(owned(db, actor, PrivateComparison, identifier))


@router.delete("/comparisons/{identifier}")
def remove(identifier: str, db: DB, actor: Actor):
    db.delete(owned(db, actor, PrivateComparison, identifier, lock=True))
    db.commit()
    return {"deleted": True}


def current(db, actor, identifier, index):
    row = owned(db, actor, PrivateComparison, identifier, lock=True)
    if index != row.setup["reviewed"] or not 0 <= index < len(row.passages):
        raise HTTPException(409, "This comparison has changed. Refresh to continue.")
    return row, row.passages[index]


def save(db, row, index, passage):
    updated = row.passages.copy()
    updated[index] = passage
    row.passages = updated
    db.commit()


@router.post("/comparisons/{identifier}/{index}/generate")
def generate(identifier: str, index: int, db: DB, actor: Actor):
    row, p = current(db, actor, identifier, index)
    now = datetime.now(timezone.utc)
    if p["raw"] or row.setup["manual"]:
        raise HTTPException(409, "Already answered.")
    if p.get("claim") and now - datetime.fromisoformat(p["started"]) < timedelta(minutes=5):
        raise HTTPException(409, "Generation in progress. Refresh shortly.")
    model, prompt = row.setup["model"], row.setup["prompt"]
    # Personal key only. The shared platform gateway is never used for inference.
    provider = studio_providers.provider_for(model)
    if (provider.name if provider else OPENROUTER) != row.setup["provider"]:
        raise HTTPException(409, "This model changed providers. Start a new comparison.")
    scope, version = studio_providers.pin(db, actor.id, [model])
    client = studio_providers.resolve(db, scope, version, actor.id)
    settings = replace(GENERATION_SETTINGS, max_prompt_price=Decimal(row.setup["input_rate"]),
                       max_completion_price=Decimal(row.setup["output_rate"]))
    claim = uuid.uuid4().hex
    save(db, row, index, dict(p, claim=claim, started=now.isoformat()))
    # No transaction or row lock held over the network. Never retry a paid call.
    try:
        answer = client.complete(model, prompt, p["source"], settings)
        output = answer.output.strip()
    except ModelGatewayError:
        output = ""
    row, p = current(db, actor, identifier, index)
    if p.get("claim") != claim:
        raise HTTPException(409, "This request was superseded.")
    updated = dict(p, claim=None)
    if not output:
        save(db, row, index, updated)
        raise HTTPException(502, "No usable answer. Your provider may have charged for this request.")
    updated.update(raw=output, cost=str(answer.usage.cost_usd), served_model=answer.usage.served_model)
    save(db, row, index, updated)
    return view(row)


@router.post("/comparisons/{identifier}/{index}/vote")
def vote(identifier: str, index: int, body: Vote, db: DB, actor: Actor):
    row, p = current(db, actor, identifier, index)
    if not p["raw"]:
        raise HTTPException(409, "Generate a baseline first.")
    outcome = body.choice
    if outcome in ("a", "b"):
        outcome = "personal" if (outcome == "a") == p["personal_first"] else "raw"
    row.setup = dict(row.setup, reviewed=index+1)
    save(db, row, index, dict(p, outcome=outcome))
    return view(row)
