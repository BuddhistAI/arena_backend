"""All funded admissions serialize on the policy row in PostgreSQL.

No network I/O while holding the lock. Pending and uncertain usage both count
toward limits. Only a worker holding the battle row may claim or settle it.
"""
from decimal import Decimal
import os
from service.configurations import DIRECT, SCRIPTS
from service import script_tool, studio_providers as routes, translation
import uuid

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import func, case, or_
from models.funding import RunFunding, PredictionJob
from models.platform import AiRun

from models import User, Evaluation
from models.user import ADMIN_ROLE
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


def save_key(db, owner, value, provider=None):
    scope = routes.key_scope(owner, provider)
    key = db.get(Credential, scope, with_for_update=True) or Credential(scope=scope)
    key.ciphertext = vault().encrypt(value.encode()).decode() if value else None
    key.suffix = value[-4:] if value else None
    key.version = uuid.uuid4().hex
    db.add(key)
    db.commit()


def credential(db, scope, version=None):
    key = db.get(Credential, scope)
    if not key or not key.ciphertext or (version and key.version != version):
        raise HTTPException(409, "A required provider key is missing, revoked or changed. Check the keys for each selected model.")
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


def _side_maximum(settings, caps, scripts):
    """The most one answer can cost, in millionths of a USD. One that runs
    scripts takes several model calls, held to this by ``InputBudget``; a
    direct one may be asked twice, when its first answer has no visible text
    (``battle_worker``)."""
    inputs, outputs = (script_tool.INPUT_CALLS, script_tool.MAX_CALLS + 1) if scripts else (2, 2)
    return (inputs * INPUT_LIMIT * Decimal(str(caps["input_price"])) +
            outputs * settings["max_tokens"] * Decimal(str(caps["output_price"])))


def _translation_maximum(settings, caps):
    """The most translating one answer can cost, in millionths of a USD. The
    translator may count the answer's tokens differently: allow twice."""
    return ((2 * settings["max_tokens"] + 1024) * Decimal(str(caps["input_price"])) +
            translation.TRANSLATION_SETTINGS.max_tokens * Decimal(str(caps["output_price"])))


PERSONAL_CAPS = {"input_price": 5, "output_price": 20}


def _check_translator(limits, model):
    if model not in limits["models"]:
        raise HTTPException(403, f"The translation model {model} is not sponsored. Ask staff to add it to the sponsored models, or use a personal OpenRouter key.")


def per_token(caps):
    """Price caps per million tokens as the gateway's settings take them."""
    return {f"max_{name}_price": Decimal(str(caps[field])) / 1000000
            for name, field in (("prompt", "input_price"), ("completion", "output_price"))}


def platform_paid(db, evaluation, plan):
    """Whether this evaluation runs on the platform's own key, unmetered: its
    owner is an admin and has not chosen a personal key. Everyone who votes
    on it, assigned evaluators included, then uses that key. Other owners need
    a personal key or staff funding."""
    if plan and plan.source == "personal":
        return False
    return db.query(User.id).filter_by(id=evaluation.owner_id, role=ADMIN_ROLE).first() is not None


def translation_caps(db, evaluation, model):
    """The price ceilings for translating this evaluation's questions, or
    None where it is not metered and keeps operator routing (as ``reserve``)."""
    policy = db.get(Policy, 1)
    plan = db.get(Allocation, evaluation.id)
    if platform_paid(db, evaluation, plan):
        return None
    if not policy and not plan and os.getenv("STUDIO_FUNDING") != "required":
        return None
    if plan and plan.source == "personal":
        return per_token(PERSONAL_CAPS)
    if not policy:
        raise HTTPException(402, "Choose a personal API key or request sponsorship in Studio.")
    _check_translator(policy.limits, model)
    return per_token(policy.limits)


def reserve(db, battle, arena):
    evaluation = db.query(Evaluation).filter_by(arena_id=arena.id).first()
    if not evaluation:
        return  # Existing unowned arenas retain operator routing.
    if db.query(User.id).filter_by(id=evaluation.owner_id, role="blocked").first():
        raise HTTPException(403, "This evaluation owner is blocked.")
    policy = db.get(Policy, 1, with_for_update=True)
    plan = db.get(Allocation, evaluation.id, with_for_update=True, populate_existing=True)
    if platform_paid(db, evaluation, plan):
        return  # Admin-owned: the platform key, as for unowned arenas.
    if not policy and (not plan or plan.source != "personal"):
        if plan:
            raise HTTPException(402, "Choose a personal API key or request sponsorship in Studio.")
        if os.getenv("STUDIO_FUNDING") == "required":
            raise HTTPException(503, "Staff must configure funding before generation.")
        return  # Compatibility until staff activate metering.
    limits = policy.limits if policy else {"input_price": 5, "output_price": 20}
    owner = evaluation.owner_id
    source = plan.source if plan else "credits"
    if arena.scripts_enabled or any(
        info["harness"] not in (DIRECT, SCRIPTS) for info in (battle.execution or {}).values()
    ):
        raise HTTPException(422, "Funded generation supports the direct API and a skill’s own scripts.")
    ids = [info["model_id"] for info in battle.execution.values()] if battle.execution else [battle.model_a, battle.model_b]
    if source != "personal" and not set(ids).issubset(limits["models"]):
        raise HTTPException(403, "Select sponsored models or use a personal OpenRouter key.")
    if battle.source_text:
        # Both answers are translated once they are there, on the same funds.
        translator = translation.translation_model()
        if source != "personal":
            _check_translator(limits, translator)
        ids = list(dict.fromkeys([*ids, translator]))
    scope, version = routes.pin(db, owner if source == "personal" else None, ids)
    caps = (PERSONAL_CAPS if source == "personal" else
            {k: limits[k] for k in ("input_price", "output_price")})
    maximum = sum(_side_maximum(side, caps, (battle.execution or {}).get(key, {}).get("harness") == SCRIPTS)
                  for key, side in battle.generation_settings.items()) / 1000000
    if battle.source_text:
        maximum += sum(_translation_maximum(side, caps) for side in battle.generation_settings.values()) / 1000000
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
                  source=source, scope=scope, version=version, started=battle.created_at,
                  state="reserved", reserved=maximum, amount=maximum, caps=caps))


def claim(db, battle):
    row = db.get(Charge, battle.id, with_for_update=True)
    if not row:
        return None
    if row.state != "reserved":
        return False
    client = routes.resolve(db, row.scope, row.version, row.owner_id if row.source == "personal" else None)
    row.state = "running"
    return client, per_token(row.caps)


def settle(db, battle, translation_cost=Decimal(0)):
    """Replace the reservation by what the Battle cost. ``translation_cost``
    is what translating its answers cost, None where that is not known."""
    row = db.get(Charge, battle.id, with_for_update=True)
    if not row or row.state not in ("reserved", "running"):
        return
    costs = (battle.cost_usd_a, battle.cost_usd_b, translation_cost)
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
    jobs = db.query(func.coalesce(func.sum(PredictionJob.amount), 0))
    jobs = jobs.filter(PredictionJob.source == source if source else PredictionJob.source != "personal")
    if month:
        jobs = jobs.filter(or_(PredictionJob.updated >= month, PredictionJob.state.in_(["queued", "running", "uncertain"])))
    if evaluation:
        jobs = jobs.filter(PredictionJob.evaluation_id == evaluation)
    if owner:
        jobs = jobs.filter(PredictionJob.created_by == owner)
    return query.scalar() + jobs.scalar()


def reserve_run(db, run, evaluation, prediction=False):
    if db.query(User.id).filter_by(id=evaluation.owner_id, role="blocked").first():
        raise HTTPException(403, "This evaluation owner is blocked.")
    policy = db.get(Policy, 1, with_for_update=True)
    plan = db.get(Allocation, evaluation.id, with_for_update=True, populate_existing=True)
    if not prediction and platform_paid(db, evaluation, plan):
        return  # Admin-owned: the platform key, as for unowned arenas.
    if not policy and (not plan or plan.source != "personal"):
        if plan:
            raise HTTPException(402, "Choose a personal API key or request sponsorship in Studio.")
        if prediction or os.getenv("STUDIO_FUNDING") == "required":
            raise HTTPException(402, "Choose a funding source first.")
        return
    if evaluation.owner_id != run.created_by:
        raise HTTPException(403, "Only the creator may start funded AI runs.")
    limits = policy.limits if policy else {"input_price": 5, "output_price": 20}
    source = plan.source if plan else "credits"
    owner = evaluation.owner_id
    ids = [run.settings["model_id"]] if prediction else (run.judge_model_ids if run.source_run_id else run.model_ids + run.judge_model_ids)
    scope, version = routes.pin(db, owner if source == "personal" else None, ids)
    if source != "personal":
        if not set(ids).issubset(limits["models"]):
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
    if prediction:
        run.source, run.scope, run.version = source, scope, version
        db.add(run)
        return
    db.flush()
    db.add(RunFunding(run_id=run.id, owner_id=owner, source=source, scope=scope, version=version))


def run_gateway(db, identifier, default):
    row = db.get(RunFunding, identifier)
    if not row:
        return default  # Pre-activation run
    return routes.resolve(db, row.scope, row.version, row.owner_id if row.source == "personal" else None)


def catalogue(db, user, default):
    """Keep configured models on their own adapters. Never forward a saved key there."""
    from ports.routing_model_gateway import RoutingModelGateway
    if not isinstance(default, RoutingModelGateway):
        return default
    default = routes.with_personal_providers(db, user, default)
    for scope in (scope_for(user.id), PLATFORM):
        key = db.get(Credential, scope)
        if key and key.ciphertext:
            return RoutingModelGateway(gateway(key), default.providers, default.config)
    return default
