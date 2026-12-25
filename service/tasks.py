"""Other calls to AIs for a paper than drafts and answers (``PaperTask``).

A purpose has a function that uses what came back: it writes the result where
it belongs, or names the problem. The worker, the cost limit and who pays are
those of ``service.drafts``.
"""
import json
import logging
from dataclasses import replace
from decimal import ROUND_UP, Decimal

from fastapi import HTTPException

from models.platform import DraftRun, PaperTask
from service import drafts

logger = logging.getLogger(__name__)
MAX_TASKS = 2000
SHORT = {"giveaway": 1000, "trial": 2000, "judge": 2000}
"""The most tokens an AI may write for a purpose with a short answer. It
bounds the cost shown before the start."""


def settings(purpose):
    return replace(drafts.TASK_SETTINGS, max_tokens=SHORT.get(purpose, drafts.TASK_SETTINGS.max_tokens))


def most(purpose, prices, system, prompt):
    """The most one call can cost, in USD. A token is at least one byte."""
    sent = drafts.ENVELOPE_TOKENS + len(system.encode()) + len(prompt.encode())
    return (sent * Decimal(prices["prompt"]) + settings(purpose).max_tokens * Decimal(prices["completion"])).quantize(
        Decimal("0.000001"), ROUND_UP)


def options(db, user, gateway, purpose, items):
    """The AIs with the most that each costs for all ``items``, which are
    pairs of an instruction and a prompt."""
    return {"payer": drafts.payer(db, user), "count": len(items),
            "models": [{"id": identifier, "name": model["name"], "first": model["first"],
                        "most_usd": float(sum((most(purpose, model["prices"], *item) for item in items), Decimal(0)))}
                       for identifier, model in drafts.models_for("written", gateway).items()]}


def known_run(db, paper, user, request_id):
    """The run this request started already, if any."""
    run = db.get(DraftRun, request_id)
    if run and (run.paper_id != paper.id or run.created_by != user.id):
        raise HTTPException(409, "Request ID already used.")
    return run


def start(db, paper, user, now, gateway, purpose, request_id, items, max_usd):
    """Queue ``items``: (subject, model id, instruction, prompt). ``paper``
    is locked. The caller commits."""
    if db.query(DraftRun.id).filter(DraftRun.paper_id == paper.id, DraftRun.status.in_(drafts.ACTIVE)).first():
        raise HTTPException(409, "The AIs are already at work.")
    if drafts.payer(db, user) is None:
        raise HTTPException(402, "Add your own OpenRouter key first: it pays for the AIs.")
    if len(items) > MAX_TASKS:
        raise HTTPException(422, f"One start can do at most {MAX_TASKS:,} pieces of work.")
    offered = drafts.models_for("written", gateway)
    writers = {writer for _, writer, _, _ in items}
    if not writers <= offered.keys():
        raise HTTPException(422, "One of these AIs is not offered any more. Choose again.")
    run = DraftRun(id=request_id, paper_id=paper.id, created_by=user.id, purpose=purpose, status="queued", created_at=now, updated_at=now,
                   models={writer: {**offered[writer]["prices"], "name": offered[writer]["name"]} for writer in writers}, spent_usd=0, unknown_usd=0)
    rows = [PaperTask(paper_id=paper.id, run_id=run.id, subject=subject, writer=writer, system=system, prompt=prompt, status="waiting",
                      most_usd=most(purpose, offered[writer]["prices"], system, prompt), updated_at=now) for subject, writer, system, prompt in items]
    run.budget_usd = sum((row.most_usd for row in rows), Decimal(0))
    if run.budget_usd > max_usd + Decimal("0.000001"):
        raise HTTPException(409, "The price has changed. Check the new cost and start again.")
    drafts._pay(db, run, user, now)
    db.add(run)
    db.flush()
    db.add_all(rows)
    return run


def latest(db, paper, purpose, lock=False):
    """``purpose`` is one purpose or several."""
    purposes = (purpose,) if isinstance(purpose, str) else purpose
    query = db.query(DraftRun).filter(DraftRun.paper_id == paper.id, DraftRun.purpose.in_(purposes)).order_by(DraftRun.created_at.desc())
    return (query.with_for_update() if lock else query).first()


def stop(db, paper, purpose, now):
    run = latest(db, paper, purpose, lock=True)
    if run and run.status in drafts.ACTIVE:
        run.cancel_requested = True
        if run.status == "queued":
            run.status, run.completed_at = "cancelled", now
        db.commit()


def state(db, paper, purpose):
    """The last run, for the page; None when there was none."""
    run = latest(db, paper, purpose)
    if run is None:
        return None
    rows = db.query(PaperTask.status).filter_by(run_id=run.id).all()
    return {"purpose": run.purpose, "status": run.status, "stopping": run.cancel_requested and run.status in drafts.ACTIVE, "total": len(rows),
            "done": sum(row.status == "done" for row in rows), "failed": sum(row.status == "failed" for row in rows),
            "spent_usd": float(run.spent_usd), "budget_usd": float(run.budget_usd), "cost_complete": run.cost_complete}


def use(db, run, task, text, now):
    """Give an output to its purpose. The problem to keep, or None."""
    from service import answer_judge, answer_key, choices
    handlers = {answer_key.PURPOSE: answer_key.use, choices.MAKE: choices.use_made, choices.CHECK: choices.use_checked, choices.REWRITE: choices.use_rewritten,
                answer_judge.TRIAL: answer_judge.use, answer_judge.JUDGE: answer_judge.use}
    try:
        with db.begin_nested():
            handlers[run.purpose](db, task, text, now)
    except Exception as exc:  # noqa: BLE001  one unusable text must not stop the others
        logger.warning("An output for %s could not be used: %s", run.purpose, exc)
        return "unusable"
    return None


def as_json(text):
    """The JSON object in an AI's answer, also inside a code block."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end < start:
        raise ValueError("no JSON object")
    value = json.loads(text[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("not a JSON object")
    return value


def texts(value, limit=20, longest=1000):
    """The usable texts of a list in an AI's answer."""
    return [item.strip()[:longest] for item in value if isinstance(item, str) and item.strip()][:limit] if isinstance(value, list) else []
