"""Generate one explicit text configuration and submit to the existing scorer."""
import json
import threading
import uuid
from datetime import timedelta
from decimal import Decimal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from models import Challenge, Evaluation, User
from models.funding import PredictionJob
from ports.clock import utc_now
from ports.model_gateway import GenerationSettings
from service import arena_model_pool, configurations, funding, packages, platform_evaluations, studio_providers
from service.submission_intake import SubmissionForm, SubmissionIntake


class Generate(BaseModel):
    request_id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    model_id: str = Field(min_length=1, max_length=180)
    prompt: str = Field("", max_length=4000)
    package_id: str | None = None
    max_tokens: int = Field(1024, ge=64, le=8192)
    budget_usd: Decimal = Field(gt=0, le=1000, decimal_places=8)


def describe(job):
    return dict(id=job.id, name=job.settings["name"], model_id=job.settings["model_id"],
                status=job.state, spent=job.spent, budget=job.budget_usd, completed=len(job.usage),
                submission_id=job.submission_id, package_hash=job.settings["package_hash"])


def inputs(db, evaluation, version):
    dataset = platform_evaluations.dataset(db, evaluation, version)
    if not dataset or not 1 <= len(dataset.cases) <= 1000 or any(
        not isinstance(item["input"], str) or item.get("media") for item in dataset.cases
    ):
        raise HTTPException(422, "Choose a benchmark with 1–1000 text inputs.")
    return [(item["id"], item["input"]) for item in dataset.cases]


def enqueue(db, user, evaluation, body, gateway, now):
    if evaluation.owner_id != user.id or evaluation.status != "published" or not evaluation.benchmark_id:
        raise HTTPException(403, "Only the owner of a published benchmark can generate predictions.")
    existing = db.get(PredictionJob, body.request_id)
    if existing:
        if existing.evaluation_id != evaluation.id or existing.created_by != user.id:
            raise HTTPException(409, "Request ID already used.")
        return describe(existing)
    model = arena_model_pool.offered_by_id(gateway, [body.model_id])[body.model_id]
    if any(not p.is_finite() or p < 0 for p in (model.prompt_price, model.completion_price)):
        raise HTTPException(422, "Model pricing is unavailable.")
    pkg = packages.allowed(db, body.package_id, user) if body.package_id else None
    if pkg and any(f["role"] == "script" for f in pkg.manifest):
        raise HTTPException(422, "Direct API requires a text-only package.")
    version = evaluation.benchmark_dataset_version
    rows = inputs(db, evaluation, version)
    if max(len(text.encode())*6 for _, text in rows) + len(body.prompt.encode()) + (pkg.context_bytes if pkg else 0) + 1100 + body.max_tokens > min(model.context_length or 32768, 131072):
        raise HTTPException(422, "Reduce context or output length. Inputs are never truncated.")
    settings = dict(name=body.name, model_id=model.id, prompt=body.prompt, package_id=body.package_id,
                    package_hash=pkg.digest if pkg else None, harness="direct-v1", dataset=version,
                    max_tokens=body.max_tokens, input_price=str(model.prompt_price), output_price=str(model.completion_price))
    job = PredictionJob(id=body.request_id, evaluation_id=evaluation.id, created_by=user.id,
                        created_at=now, updated=now, settings=settings, state="queued",
                        budget_usd=body.budget_usd, amount=body.budget_usd)
    funding.reserve_run(db, job, evaluation, prediction=True)
    if db.query(PredictionJob).filter_by(evaluation_id=evaluation.id).filter(PredictionJob.state.in_(["queued","running"])).count():
        raise HTTPException(409, "A prediction job is already active.")
    db.commit()
    return describe(job)


def process(db, storage, queue, clock=utc_now):
    db.query(PredictionJob).filter(PredictionJob.state=="running", PredictionJob.updated < clock()-timedelta(minutes=15)).update({"state":"uncertain"})
    job = db.query(PredictionJob).filter_by(state="queued").order_by(PredictionJob.created_at).with_for_update(skip_locked=True).first()
    if not job:
        db.commit()
        return
    job.state, job.updated = "running", clock()
    identifier, settings = job.id, job.settings
    db.commit()
    pending = False
    try:
        evaluation = db.get(Evaluation, job.evaluation_id)
        rows = inputs(db, evaluation, settings["dataset"])
        files = configurations.resources(db, lambda: storage, settings)
        options = GenerationSettings(temperature=0, max_tokens=settings["max_tokens"],
            exclude_reasoning=True, max_prompt_price=Decimal(settings["input_price"]),
            max_completion_price=Decimal(settings["output_price"]))
        outputs = []
        for case_id, text in rows:
            db.refresh(job)
            if job.state != "running":
                return
            message = configurations.user_message(files, text)
            upper = (len(message.encode())+len(settings["prompt"].encode())+1024)*options.max_prompt_price + options.max_tokens*options.max_completion_price
            if job.spent + upper > job.budget_usd:
                job.state, job.amount = "budget_exhausted", job.spent
                db.commit()
                return
            client = studio_providers.resolve(db, job.scope, job.version, job.created_by if job.source=="personal" else None)
            db.commit()
            pending = True
            answer = client.complete(settings["model_id"], settings["prompt"], message, options)
            db.refresh(job, with_for_update=True)
            if job.state != "running":
                return
            job.spent += answer.usage.cost_usd
            job.usage = [*job.usage, dict(id=case_id, usd=str(answer.usage.cost_usd),
                         input_tokens=answer.usage.prompt_tokens, output_tokens=answer.usage.completion_tokens)]
            job.updated = clock()
            job.amount = max(job.amount, job.spent)
            db.commit()
            pending = False
            if answer.usage.cost_usd > upper:
                raise ValueError("Provider exceeded quote.")
            outputs.append(json.dumps({"id":case_id,"prediction":answer.output}, ensure_ascii=False))
        challenge = db.get(Challenge, evaluation.benchmark_id)
        form = SubmissionForm(type="model", name=settings["name"], description="Direct API · " + settings["model_id"],
            predictions=("\n".join(outputs)+"\n").encode(), execution_model=settings["model_id"])
        intake = SubmissionIntake(db=db, storage=storage, submission_queue=queue, clock=clock)
        submission = intake.submit(challenge, db.get(User, job.created_by), form)
        job.submission_id, job.state, job.amount = submission.id, "submitted", job.spent
        db.commit()
    except Exception:
        db.rollback()
        job = db.get(PredictionJob, identifier, with_for_update=True)
        if job.state == "running":
            job.state = "uncertain" if pending else "failed"
            if not pending:
                job.amount = job.spent
            db.commit()


def start():
    from database import SessionLocal
    from ports.object_storage import get_object_storage
    from submission_worker import get_submission_queue
    def loop():
        stop = threading.Event()
        while not stop.wait(5):
            try:
                with SessionLocal() as db:
                    if db.query(PredictionJob.id).filter(PredictionJob.state.in_(["queued", "running"])).first():
                        process(db, get_object_storage(), get_submission_queue())
            except Exception:
                continue
    threading.Thread(target=loop, daemon=True, name="studio-predictions").start()
