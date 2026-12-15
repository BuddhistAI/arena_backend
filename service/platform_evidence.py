"""Read-only, version-pinned evidence for people inspecting rankings.

No model calls, no unrestricted source metadata, no reference answers for
ongoing or blind evaluations. Anonymous visitors see a fixed sample only.
"""
import json
import uuid
from collections import OrderedDict
from threading import Lock
from time import monotonic

from fastapi import HTTPException

from models.platform import AiAnswer, AiComparison, AiRun
from models.arena_question import ArenaQuestion
from service import platform_evaluations as evaluations


# Per-process limit for authenticated evidence reads. The fixed public sample
# cannot be enlarged by repeated or differently filtered anonymous requests.
_LIMIT = 120
_WINDOW = 60
_requests = OrderedDict()
_lock = Lock()


def limit_reads(user_id):
    now = monotonic()
    with _lock:
        while _requests and next(iter(_requests.values()))[0] + _WINDOW <= now:
            _requests.popitem(last=False)
        start, count = _requests.get(user_id, (now, 0))
        if start + _WINDOW <= now:
            start, count = now, 0
        if count >= _LIMIT:
            raise HTTPException(429, "Too many benchmark requests. Try again shortly.",
                                headers={"Retry-After": "60"})
        _requests[user_id] = (start, count + 1)
        if len(_requests) > 10000:
            _requests.popitem(last=False)


def _run(db, evaluation, method, run_id):
    if run_id and method != "ai":
        raise HTTPException(404, "AI run not found.")
    if method != "ai":
        return None
    query = db.query(AiRun).filter(
        AiRun.evaluation_id == evaluation.id,
        AiRun.status.in_(["completed", "budget_exhausted"]),
    )
    if run_id:
        try:
            query = query.filter(AiRun.id == uuid.UUID(run_id))
        except ValueError:
            raise HTTPException(404, "AI run not found.") from None
    else:
        query = query.filter(AiRun.dataset_version == evaluation.dataset_version,
                             AiRun.status == "completed")
    row = query.order_by(AiRun.created_at.desc(), AiRun.id).first()
    if run_id and row is None:
        raise HTTPException(404, "AI run not found.")
    return row


def _summary(case):
    meta = case.get("metadata") or {}
    if not isinstance(meta, dict):
        meta = {}
    source = meta.get("source") or {}
    if not isinstance(source, dict):
        source = {}
    translation = meta.get("translation") or {}
    if not isinstance(translation, dict):
        translation = {}
    return dict(id=str(case["id"]), input=case["input"],
                topic=meta.get("topic") if isinstance(meta.get("topic"), str) else None,
                tags=[x for x in (case.get("tags") or []) if isinstance(x, str)],
                source_title=source.get("title") if isinstance(source.get("title"), str) else None,
                source_page_start=source.get("pdf_page_start") if isinstance(source.get("pdf_page_start"), int) else None,
                source_page_end=source.get("pdf_page_end") if isinstance(source.get("pdf_page_end"), int) else None,
                translation_reviewed=translation.get("human_reviewed") if isinstance(translation.get("human_reviewed"), bool) else None)


def _search_text(value):
    # Script benchmarks can have structured inputs such as audio metadata.
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def read(db, evaluation, method, run_id=None, case_id=None, q=None, topic=None, limit=50, offset=0, full_access=False, sample_access=False):
    if method not in evaluation.methods:
        raise HTTPException(404, "This evaluation does not use that method.")
    run = _run(db, evaluation, method, run_id)
    version = run.dataset_version if run else (
        evaluation.benchmark_dataset_version if method == "script" else evaluation.dataset_version)
    if run:
        cases = run.inputs
    else:
        dataset = evaluations.dataset(db, evaluation, version) if version else None
        cases = dataset.cases if dataset else []
        if not cases and method == "human" and evaluation.arena_id:
            cases = [dict(id=str(row.id), input=row.text_en or row.text) for row in
                     db.query(ArenaQuestion).filter_by(arena_challenge_id=evaluation.arena_id)
                     .order_by(ArenaQuestion.number)]
    case_count = len(cases)
    methodology_allowed = full_access or sample_access
    # Choose the sample before applying any user-controlled filters or IDs.
    if not full_access:
        # Explicit historical run links cannot expose additional public samples.
        if run_id and run and _run(db, evaluation, method, None) != run:
            sample_access = False
        cases = cases[:3] if sample_access else []
    reference_allowed = bool(run and run.status == "completed" and run.reference_mode == "reference")
    if case_id is not None:
        case = next((item for item in cases if str(item["id"]) == case_id), None)
        if case is None:
            raise HTTPException(404, "Test case not found in this version.")
        result = _summary(case)
        result["reference"] = case.get("reference") if reference_allowed else None
        result["answers"] = []
        result["comparisons"] = []
        if run:
            planned = {(str(pair["input_id"]), model)
                       for pair in run.pairings for model in (pair["model_a"], pair["model_b"])}
            models = set(run.model_ids) if run.generate_all_answers else {model for cid, model in planned if cid == case_id}
            answers = db.query(AiAnswer).filter_by(run_id=run.source_run_id or run.id, input_id=case_id)
            result["answers"] = [dict(model_id=row.model_id, output=row.output,
                finish_reason=(row.usage or {}).get("finish_reason"))
                for row in answers if row.model_id in models]
            comparisons = db.query(AiComparison).filter_by(run_id=run.id, input_id=case_id, status="completed").order_by(AiComparison.sequence)
            result["comparisons"] = [dict(id=str(row.id), model_a=row.model_a, model_b=row.model_b,
                result=row.result, judgements=[dict(judge_model_id=j.get("judge_model_id"), verdict=j.get("verdict"),
                                                   reason=j.get("reason")) for j in (row.judgements or [])])
                for row in comparisons]
        return result
    rows = [_summary(case) for case in cases]
    topics = sorted({row["topic"] for row in rows if row["topic"]})
    matching = [row for row in rows if (not topic or row["topic"] == topic)
                and (not q or q.casefold() in _search_text(row["input"]).casefold())]
    return dict(items=matching[offset:offset+limit], total=len(matching), case_count=case_count, topics=topics,
                full_access=full_access, sample_count=min(3, case_count) if sample_access else 0,
                dataset_version=version, run_id=str(run.id) if run else None,
                reference_mode=run.reference_mode if run else None, references_available=reference_allowed and bool(full_access or sample_access),
                methodology=dict(status=run.status, completed_at=run.completed_at,
                    model_ids=run.model_ids, judge_model_ids=run.judge_model_ids, prompt=run.prompt,
                    judge_instructions=run.judge_instructions, generation_settings=run.generation_settings,
                    pairing_protocol=run.pairing_protocol, judging_protocol=run.judging_protocol,
                    rubric=run.rubric, total_pairs=run.total_pairs, completed_pairs=run.completed_pairs)
                if run and methodology_allowed else None)
