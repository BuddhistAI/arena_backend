"""All funded admissions serialize on the policy row in PostgreSQL.

No network I/O while holding the lock. Pending and uncertain usage both count
toward limits. Only a worker holding the battle row may claim or settle it.
"""
from decimal import Decimal
import os
import uuid

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import func, case, or_
from models.funding import RunFunding
from models.platform import AiRun

from models import User, Evaluation
from models.funding import Account, Allocation, Charge, Credential, Policy
from ports.openrouter_model_gateway import OpenRouterModelGateway

PLATFORM = "platform"
INPUT_LIMIT = 131072


def vault():
    try:
        return Fernet(os.environ["STUDIO_KEY_ENCRYPTION"])
    except (KeyError, ValueError):
        raise HTTPException(503, "Credential storage is unavailable.") from None


def scope_for(owner):
    return f"user:{owner}" if owner is not None else PLATFORM


def save_key(db, owner, value):
    scope = scope_for(owner)
    key = db.get(Credential, scope, with_for_update=True) or Credential(scope=scope)
    key.ciphertext = vault().encrypt(value.encode()).decode() if value else None
    key.suffix = value[-4:] if value else None
    key.version = uuid.uuid4().hex
    db.add(key)
    db.commit()


def credential(db, scope, version=None):
    key = db.get(Credential, scope)
    if not key or not key.ciphertext or (version and key.version != version):
        raise HTTPException(409, "The selected OpenRouter key is unavailable or changed.")
    return key


def decrypt(key):
    try:
        return vault().decrypt(key.ciphertext.encode()).decode()
    except InvalidToken:
        raise HTTPException(503, "Credential storage is unavailable.") from None


def gateway(key):
    return OpenRouterModelGateway(api_key=decrypt(key))


def account(db, owner, allowance):
    # Lock on the existing user even on the first visit.
    user = db.get(User, owner, with_for_update=True)
    if not user:
        raise HTTPException(404, "User not found.")
    row = db.get(Account, owner)
    if not row:
        row = Account(user_id=owner, allowance=allowance)
        db.add(row)
        db.flush()
    return row


def totals(query):
    return query.with_entities(func.count(Charge.battle_id), func.coalesce(func.sum(Charge.amount), 0)).one()


def sponsored(db):
    return db.query(Charge).filter(Charge.source != "personal", Charge.state != "released")


def reserve(db, battle, arena):
    evaluation = db.query(Evaluation).filter_by(arena_id=arena.id).first()
    if not evaluation:
        return  # Existing unowned arenas retain operator routing.
    policy = db.get(Policy, 1, with_for_update=True)
    if not policy:
        if os.getenv("STUDIO_FUNDING") == "required":
            raise HTTPException(503, "Staff must configure funding before generation.")
        return  # Compatibility until staff activate metering.
    limits = policy.limits
    owner = evaluation.owner_id
    plan = db.get(Allocation, evaluation.id)
    source = plan.source if plan else "credits"
    if battle.source_text or arena.scripts_enabled or any(
        info["harness"] != "direct-v1" for info in (battle.execution or {}).values()
    ):
        raise HTTPException(422, "Funded generation supports direct API without scripts or extra translation calls.")
    ids = [info["model_id"] for info in battle.execution.values()] if battle.execution else [battle.model_a, battle.model_b]
    from ports.provider_config import parse_provider_config
    configured = parse_provider_config(os.getenv("ARENA_MODEL_PROVIDERS") or "[]")
    if any(model.id in ids for provider in configured for model in provider.models):
        raise HTTPException(422, "This custom adapter cannot enforce OpenRouter price ceilings.")
    if source != "personal" and not set(ids).issubset(limits["models"]):
        raise HTTPException(403, "Select sponsored models or use a personal OpenRouter key.")
    key = credential(db, scope_for(owner if source == "personal" else None))
    caps = {k: limits[k] for k in ("input_price", "output_price")}
    maximum = sum(INPUT_LIMIT * Decimal(str(caps["input_price"])) +
                  side["max_tokens"] * Decimal(str(caps["output_price"]))
                  for side in battle.generation_settings.values()) / 1000000
    history = db.query(Charge).filter(Charge.state != "released", Charge.source == source)
    count, spent = totals(history.filter_by(evaluation_id=evaluation.id))
    if source == "personal":
        budget = plan.budget
    elif source == "sponsored":
        if count >= plan.sponsored:
            raise HTTPException(402, "Evaluation sponsorship exhausted.")
        budget = plan.sponsor_budget
    else:
        credits = account(db, owner, limits["allowance"])
        used, _ = totals(history.filter_by(owner_id=owner))
        if used >= credits.allowance:
            raise HTTPException(402, "Creator credits exhausted. Add an OpenRouter key or request more credits in Studio.")
        budget = limits["evaluation_usd"]
    spent += ai_total(db, evaluation=evaluation.id, source=source)
    if spent + maximum > Decimal(str(budget)):
        raise HTTPException(402, "Evaluation budget cannot cover the next battle.")
    if source != "personal":
        today = battle.created_at.replace(hour=0, minute=0, second=0, microsecond=0)
        month = sponsored(db).filter(Charge.started >= today.replace(day=1))
        if month.filter_by(owner_id=owner).filter(Charge.started >= today).count() >= limits["daily"]:
            raise HTTPException(429, "Daily sponsored limit reached.")
        for query, field in ((month, "monthly_usd"), (month.filter_by(owner_id=owner), "user_usd")):
            ai = ai_total(db, month=today.replace(day=1), owner=owner if field == "user_usd" else None)
            if totals(query)[1] + maximum + ai > Decimal(str(limits[field])):
                raise HTTPException(402, "Monthly generation budget exhausted.")
    db.add(Charge(battle_id=battle.id, evaluation_id=evaluation.id, owner_id=owner,
                  source=source, scope=key.scope, version=key.version, started=battle.created_at,
                  state="reserved", reserved=maximum, amount=maximum, caps=caps))


def claim(db, battle):
    row = db.get(Charge, battle.id, with_for_update=True)
    if not row:
        return None
    if row.state != "reserved":
        return False
    client = gateway(credential(db, row.scope, row.version))
    row.state = "running"
    return client, {f"max_{name}_price": Decimal(str(row.caps[field])) / 1000000
                    for name, field in (("prompt", "input_price"), ("completion", "output_price"))}


def settle(db, battle):
    row = db.get(Charge, battle.id, with_for_update=True)
    if not row or row.state not in ("reserved", "running"):
        return
    costs = (battle.cost_usd_a, battle.cost_usd_b)
    if row.state == "reserved":
        row.state, row.amount = "released", 0
    elif None in costs:
        # A timeout or cancellation need not mean the provider didn't bill.
        row.state = "uncertain"
        row.amount = max(row.reserved, sum(value or 0 for value in costs))
    else:
        row.state, row.amount = "settled", sum(costs)


def ai_total(db, *, evaluation=None, source=None, owner=None, month=None):
    pending = AiRun.status.in_(("queued", "running"))
    amount = case((or_(pending, AiRun.cost_complete.is_(False)), AiRun.budget_usd), else_=AiRun.spent_usd)
    query = db.query(func.coalesce(func.sum(amount), 0)).select_from(AiRun).join(
        RunFunding, RunFunding.run_id == AiRun.id)
    query = query.filter(RunFunding.source == source if source else RunFunding.source != "personal")
    if month:
        query = query.filter(or_(pending, func.coalesce(AiRun.completed_at, AiRun.created_at) >= month))
    if evaluation:
        query = query.filter(AiRun.evaluation_id == evaluation)
    if owner:
        query = query.filter(RunFunding.owner_id == owner)
    return query.scalar()


def reserve_run(db, run, evaluation):
    policy = db.get(Policy, 1, with_for_update=True)
    if not policy:
        if os.getenv("STUDIO_FUNDING") == "required":
            raise HTTPException(503, "Staff must configure funding first.")
        return
    if evaluation.owner_id != run.created_by:
        raise HTTPException(403, "Only the creator may start funded AI runs.")
    limits = policy.limits
    plan = db.get(Allocation, evaluation.id)
    source = plan.source if plan else "credits"
    owner = evaluation.owner_id
    key = credential(db, scope_for(owner if source == "personal" else None))
    if source != "personal":
        if not set(run.model_ids + run.judge_model_ids).issubset(limits["models"]):
            raise HTTPException(403, "Choose sponsored contestants and judges or select a personal key.")
        month = run.created_at.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        human = sponsored(db).filter(Charge.started >= month)
        for user, field in ((None, "monthly_usd"), (owner, "user_usd")):
            _, charged = totals(human.filter_by(owner_id=user) if user else human)
            if ai_total(db, owner=user, month=month) + charged + run.budget_usd > Decimal(str(limits[field])):
                raise HTTPException(402, "Monthly sponsored budget exhausted.")
    budget = (plan.budget if source == "personal" else plan.sponsor_budget
              if source == "sponsored" else Decimal(str(limits["evaluation_usd"])))
    _, human_cost = totals(db.query(Charge).filter_by(evaluation_id=evaluation.id, source=source))
    if human_cost + ai_total(db, evaluation=evaluation.id, source=source) + run.budget_usd > budget:
        raise HTTPException(402, "Evaluation budget cannot cover the AI run.")
    db.flush()
    db.add(RunFunding(run_id=run.id, owner_id=owner, source=source, scope=key.scope, version=key.version))


def run_gateway(db, identifier, default):
    row = db.get(RunFunding, identifier)
    if not row:
        return default  # Pre-activation run
    return gateway(credential(db, row.scope, row.version))


def catalogue(db, user, default):
    """Keep configured models on their own adapters. Never forward a saved key there."""
    from ports.routing_model_gateway import RoutingModelGateway
    if not isinstance(default, RoutingModelGateway):
        return default
    for scope in (scope_for(user.id), PLATFORM):
        key = db.get(Credential, scope)
        if key and key.ciphertext:
            return RoutingModelGateway(gateway(key), default.providers, default.config)
    return default
