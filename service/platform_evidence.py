"""Read-only, version-pinned evidence for people inspecting rankings.

No model calls, no unrestricted source metadata, no reference answers for
ongoing or blind evaluations. Anonymous visitors see a fixed sample only.
"""
import json
import re
import uuid
from collections import OrderedDict
from threading import Lock
from time import monotonic

from fastapi import HTTPException

from models.platform import AiAnswer, AiComparison, AiRun
from models.arena_question import ArenaQuestion
from models.battle import SIDES, Battle, BattleStatus
from service import platform_evaluations as evaluations, studio_translation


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


TIBETAN = re.compile(r"[\u0f00-\u0fff]")
MAX_VOTED_BATTLES = 50
"""The latest votes shown on one question."""


def _in_both(text, translated):
    """A model's answer by language. Where it was not translated, it is
    there only in the language it is mostly written in."""
    if translated is not None:
        return dict(en=text, bo=translated)
    tibetan = len(TIBETAN.findall(text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return dict(en=None, bo=text) if tibetan > latin else dict(en=text, bo=None)


def _question_fields(question, evaluation, now):
    """A human voting question in both languages, and how its translation
    stands: done, translating, failed, missing, or None where this challenge
    is not kept in both."""
    if question is None:
        return {}
    given, tibetan = question.for_models
    if question.is_translated:
        return dict(input_en=given, input_bo=tibetan, translation="done")
    status = None
    if evaluation.arena_id and studio_translation.into(evaluation):
        status = "translating" if question.is_translating(now) else "failed" if question.translation_error else "missing"
    return dict(translation=status)


def _voted_battles(db, question):
    """The question's Battles that were voted on, latest first, without who
    voted."""
    battles = (db.query(Battle).filter(Battle.question_id == question.id, Battle.status == BattleStatus.VOTED)
               .order_by(Battle.voted_at.desc(), Battle.id))
    total = battles.count()
    rows = []
    for battle in battles.limit(MAX_VOTED_BATTLES):
        answers = {}
        for side in SIDES:
            info = (battle.execution or {}).get(side) or {}
            model = getattr(battle, f"arena_model_{side}")
            answers[side] = dict(model_id=info.get("model_id") or model.id, name=model.display_name,
                                 **_in_both(getattr(battle, f"output_{side}") or "", getattr(battle, f"output_{side}_translated")))
        rows.append(dict(id=str(battle.id), voted_at=battle.voted_at, result=battle.result.value,
                         translation_failed=battle.output_translation_error is not None, **answers))
    return dict(battles=rows, battle_count=total)


def _search_text(value):
    # Script benchmarks can have structured inputs such as audio metadata.
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def read(db, evaluation, method, run_id=None, case_id=None, q=None, topic=None, limit=50, offset=0, full_access=False, sample_access=False,
         manager=False, now=None, blind=False):
    """``manager`` (the owner or an admin) also gets the answers of human
    voting: they name the models, which would influence voters. ``blind``:
    the viewer may still grade these answers (``access.grading_is_blind``), so
    nothing of the AI judge's run is shown but its ranking."""
    if blind and method == "ai":
        full_access = sample_access = False
    if method not in evaluation.methods:
        raise HTTPException(404, "This evaluation does not use that method.")
    run = _run(db, evaluation, method, run_id)
    # The correct answers of an exam paper stay with those who manage the test.
    key_private = bool(run) and evaluation.paper_id is not None and not manager
    version = run.dataset_version if run else (
        evaluation.benchmark_dataset_version if method == "script" else evaluation.dataset_version)
    if run:
        cases = run.inputs
    else:
        dataset = evaluations.dataset(db, evaluation, version) if version else None
        cases = dataset.cases if dataset else []
    questions = {}
    if method == "human" and evaluation.arena_id:
        # A question has the text of its case, which is unique among them.
        rows = (db.query(ArenaQuestion).filter_by(arena_challenge_id=evaluation.arena_id)
                .order_by(ArenaQuestion.number).all())
        if not cases:
            cases = [dict(id=str(row.id), input=row.text) for row in rows]
        questions = {row.text: row for row in rows}

    def summary(case):
        found = questions.get(case["input"]) if questions and isinstance(case["input"], str) else None
        return dict(_summary(case), **_question_fields(found, evaluation, now))

    case_count = len(cases)
    methodology_allowed = full_access or sample_access
    # Choose the sample before applying any user-controlled filters or IDs.
    if not full_access:
        # Explicit historical run links cannot expose additional public samples.
        if run_id and run and _run(db, evaluation, method, None) != run:
            sample_access = False
        cases = cases[:3] if sample_access else []
    reference_allowed = bool(run and run.status == "completed" and run.reference_mode == "reference" and not key_private)
    if case_id is not None:
        case = next((item for item in cases if str(item["id"]) == case_id), None)
        if case is None:
            raise HTTPException(404, "Test case not found in this version.")
        result = summary(case)
        result["reference"] = case.get("reference") if reference_allowed else None
        result["answers"] = []
        result["comparisons"] = []
        if manager and case["input"] in questions:
            question = questions[case["input"]]
            result.update(_voted_battles(db, question), translation_error=question.translation_error)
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
                                                   reason=None if key_private and run.reference_mode == "reference" else j.get("reason")) for j in (row.judgements or [])])
                for row in comparisons]
        return result
    rows = [summary(case) for case in cases]
    topics = sorted({row["topic"] for row in rows if row["topic"]})
    matching = [row for row in rows if (not topic or row["topic"] == topic)
                and (not q or any(q.casefold() in _search_text(row[key]).casefold()
                                     for key in ("input", "input_en", "input_bo") if row.get(key)))]
    untranslated = sum(row.get("translation") in ("missing", "failed") for row in rows)
    return dict(items=matching[offset:offset+limit], total=len(matching), case_count=case_count, topics=topics,
                # What a manager can still have translated.
                untranslated_count=untranslated if manager else 0,
                translating=any(row.get("translation") == "translating" for row in rows),
                full_access=full_access, withheld_until_closed=bool(blind and method == "ai"), sample_count=min(3, case_count) if sample_access else 0,
                dataset_version=version, run_id=str(run.id) if run else None,
                reference_mode=run.reference_mode if run else None, references_available=reference_allowed and bool(full_access or sample_access),
                methodology=dict(status=run.status, completed_at=run.completed_at,
                    model_ids=run.model_ids, judge_model_ids=run.judge_model_ids, prompt=run.prompt,
                    judge_instructions=run.judge_instructions, generation_settings=run.generation_settings,
                    pairing_protocol=run.pairing_protocol, judging_protocol=run.judging_protocol,
                    rubric=run.rubric, total_pairs=run.total_pairs, completed_pairs=run.completed_pairs)
                if run and methodology_allowed else None)
