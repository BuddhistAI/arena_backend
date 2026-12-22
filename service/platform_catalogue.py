"""Discovery and rankings from existing evidence, never fixture scores.

Every recommendation refers to one evaluation and one method. Best value uses
a disclosed eligibility rule, not division by Elo's arbitrary starting value.
"""
import datetime
import uuid
import unicodedata
from collections import Counter, defaultdict
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from models import ArenaChallenge, ArenaModel, Battle, Challenge, Rating, Submission
from models.arena_challenge import ArenaChallengeAccess, ArenaChallengeStatus
from models.arena_model_pool import ArenaModelPoolEntry
from models.battle import BattleStatus, VoteResult
from models.platform import AiAnswer, AiComparison, AiRun, Evaluation, EvaluationMember, DatasetVersion
from models.submission import SubmissionStatus
from models.user import User
from service import platform_access as access
from service import platform_terms as terms
from service.leaderboard import read_leaderboard
from service.rating import new_ratings, k_factor

TASKS = [
    {"id": "question_answer", "label": "Buddhist Knowledge"},
    {"id": "translation", "label": "Buddhist Translation"},
    {"id": "ocr", "label": "OCR & text recognition"},
    {"id": "transcription", "label": "Speech transcription"},
    {"id": "text_correction", "label": "Text correction"},
    {"id": "summarization", "label": "Summarization"},
    {"id": "segmentation", "label": "Text segmentation"},
    {"id": "search", "label": "Search & retrieval"},
    {"id": "other", "label": "Other tasks"},
]
# The one list of languages offered by every language picker in the frontend.
LANGUAGES = [
    {"code": code, "label": label} for code, label in [
        ("bo", "Tibetan"), ("en", "English"), ("pi", "Pāli"), ("sa", "Sanskrit"),
        ("zh", "Chinese"), ("ja", "Japanese"), ("ko", "Korean"), ("th", "Thai"),
        ("vi", "Vietnamese"), ("my", "Burmese"), ("si", "Sinhala"), ("hi", "Hindi"),
        ("ne", "Nepali"), ("dz", "Dzongkha"), ("km", "Khmer"), ("mn", "Mongolian"),
        ("fr", "French"), ("de", "German"), ("es", "Spanish"), ("it", "Italian"),
        ("pt", "Portuguese"), ("ru", "Russian"), ("ar", "Arabic"), ("nl", "Dutch"),
        ("sv", "Swedish"), ("no", "Norwegian"), ("da", "Danish"), ("fi", "Finnish"),
        ("pl", "Polish"), ("tr", "Turkish"),
    ]
]
METHODS = [{"id": "human", "label": "Human grading"}, {"id": "ai", "label": "AI grading"}, {"id": "script", "label": "Rule-based grading"}]
DEFAULT_TAGS = list(terms.DEFAULT_TAG_NAMES)
MIN_HUMAN_VOTES = 10
VALUE_NOTE = "Most efficient: the lowest measured mean response cost among at least two models within 50 Elo of the leader, each with at least 10 votes and 10 separately generated, priced answers. Costs exclude judging. No AI is named without this evidence."
INCOMPLETE_COST_NOTE = "Average response costs and the most efficient AI are unavailable until billing for the run that generated these answers is confirmed complete."


def fold(value):
    return "".join(c for c in unicodedata.normalize("NFD", str(value or "")) if not unicodedata.combining(c)).casefold()


def public_id(evaluation):
    return getattr(evaluation, "_legacy_id", None) or str(evaluation.id)


def legacy_arena(db, arena):
    evaluation = Evaluation(
        id=arena.id, owner_id=arena.created_by, name=arena.name,
        description=arena.description or "", task=arena.type.value,
        input_language=arena.source_language, output_language=arena.target_language,
        tags=[], methods=["human"], participant_access="team" if arena.access == ArenaChallengeAccess.EVALUATORS else "public",
        result_visibility="public", status="published" if arena.status == ArenaChallengeStatus.LIVE else "archived",
        prompt=arena.prompt, model_ids=[r.arena_model_id for r in db.query(ArenaModelPoolEntry).filter(ArenaModelPoolEntry.arena_challenge_id == arena.id)],
        judge_model_ids=[], arena_id=arena.id, dataset_version=0,
        created_at=arena.created_at, updated_at=arena.closed_at or arena.created_at,
    )
    from models.configuration import Configuration
    entries = db.query(Configuration, ArenaModel.display_name).join(ArenaModel, ArenaModel.id == Configuration.id).filter(
        Configuration.arena_id == arena.id, Configuration.settings.isnot(None)).order_by(Configuration.id).all()
    if entries:
        evaluation.configurations = [dict(name=name, model_id=entry.model_id, harness=entry.harness,
            package_id=entry.package_id, temperature=entry.settings["temperature"], max_tokens=entry.settings["max_tokens"])
            for entry, name in entries]
        evaluation.model_ids = list(dict.fromkeys(entry.model_id for entry, _ in entries))
    evaluation._legacy_id = f"arena:{arena.id}"
    return evaluation


def legacy_benchmark(benchmark):
    name = fold(benchmark.category.name if benchmark.category else "")
    task = {"mt": "translation", "stt": "transcription", "asr": "transcription", "qa": "question_answer", "mcq": "question_answer"}.get(name, name or "other")
    evaluation = Evaluation(
        id=benchmark.id, owner_id=benchmark.created_by, name=benchmark.title,
        description=benchmark.description or "", task=task, input_language="", output_language="",
        tags=[], methods=["script"], participant_access="public", result_visibility="public",
        status="published", model_ids=[], judge_model_ids=[], benchmark_id=benchmark.id,
        dataset_version=0, created_at=benchmark.created_at, updated_at=benchmark.updated_at,
    )
    evaluation._legacy_id = f"benchmark:{benchmark.id}"
    return evaluation


def lookup(db: Session, evaluation_id: str, user: User | None, *, manage=False):
    try:
        prefix, raw = evaluation_id.split(":", 1) if ":" in evaluation_id else ("", evaluation_id)
        identifier = uuid.UUID(raw)
    except (ValueError, AttributeError):
        raise HTTPException(404, "Evaluation not found.") from None
    if prefix == "arena":
        result = access.for_arena(db, identifier)
        if result is None:
            arena = db.get(ArenaChallenge, identifier)
            result = legacy_arena(db, arena) if arena else None
    elif prefix == "benchmark":
        result = access.for_benchmark(db, identifier)
        if result is None:
            benchmark = db.get(Challenge, identifier)
            result = legacy_benchmark(benchmark) if benchmark and benchmark.deleted_at is None else None
    elif not prefix:
        result = db.get(Evaluation, identifier)
    else:
        result = None
    if result is None or not access.visible(db, result, user):
        raise HTTPException(404, "Evaluation not found or not shared with you.")
    if manage and not access.manages(result, user):
        raise HTTPException(403, "Only the evaluation owner or an administrator can manage it.")
    return result


def stored(db, evaluation):
    """Adopt an owned legacy evaluation only when an owner edits it."""
    if not getattr(evaluation, "_legacy_id", None):
        return evaluation
    del evaluation._legacy_id
    evaluation.id = uuid.uuid4()
    db.add(evaluation)
    db.flush()
    if evaluation.arena_id:
        from models.arena_challenge_evaluator import ArenaChallengeEvaluator
        for member in db.query(ArenaChallengeEvaluator).filter(ArenaChallengeEvaluator.arena_challenge_id == evaluation.arena_id):
            db.add(EvaluationMember(evaluation_id=evaluation.id, user_id=member.user_id, added_by=member.added_by, created_at=member.added_at))
    return evaluation


# Case counts of saved dataset versions, by (evaluation id, version). A saved
# version never changes (an edit adds the next version), so a count, once
# read, holds until the process restarts.
_dataset_sizes: dict[tuple[str, int], int] = {}


def dataset_size(db, evaluation_id, version):
    """How many cases a dataset version holds, or None when there is none.

    The database counts them, so the cases (thousands, for some datasets)
    are never loaded just to be counted, and each version is counted once.
    Lists call this for every evaluation on every request.
    """
    if not version:
        return None
    key = (str(evaluation_id), version)
    if key not in _dataset_sizes:
        size = (db.query(func.json_array_length(DatasetVersion.cases))
                .filter(DatasetVersion.evaluation_id == evaluation_id, DatasetVersion.version == version)
                .scalar())
        if size is None:
            return None  # not saved yet; it may be soon
        _dataset_sizes[key] = size
    return _dataset_sizes[key]


def _shared_costs(db, evaluation):
    """What each saved answer cost, by model, where people grade the AI
    judge's run; None elsewhere."""
    if not evaluation.shared_answers or not evaluation.shared_run_id:
        return None
    if not _candidate_cost_complete(db, db.get(AiRun, evaluation.shared_run_id)):
        return {}
    costs = defaultdict(list)
    for model_id, usage in db.query(AiAnswer.model_id, AiAnswer.usage).filter(AiAnswer.run_id == evaluation.shared_run_id):
        if (usage or {}).get("cost_usd") is not None:
            costs[model_id].append(float(usage["cost_usd"]))
    return costs


def _human_rows(db, evaluation):
    if evaluation.arena_id is None:
        return [], 0, None
    arena = db.get(ArenaChallenge, evaluation.arena_id)
    skill = (arena.skill_source or {}) if arena else {}
    ratings = db.query(Rating, ArenaModel.display_name).join(ArenaModel, ArenaModel.id == Rating.arena_model_id).filter(Rating.arena_challenge_id == evaluation.arena_id).order_by(Rating.rating.desc(), Rating.vote_count.desc(), ArenaModel.display_name).all()
    # Only what the ranking reads: never the questions or the answers, which
    # are most of a vote's size.
    battles = db.query(
        Battle.model_a, Battle.model_b, Battle.result, Battle.execution, Battle.voted_at,
        Battle.prompt_tokens_a, Battle.completion_tokens_a, Battle.cost_usd_a,
        Battle.prompt_tokens_b, Battle.completion_tokens_b, Battle.cost_usd_b,
    ).filter(Battle.arena_challenge_id == evaluation.arena_id, Battle.status == BattleStatus.VOTED).all()
    # Saved answers cost once, however often people compare them.
    shared_costs = _shared_costs(db, evaluation)
    costs, credits, counts = defaultdict(list), defaultdict(float), defaultdict(int)
    metrics = defaultdict(list)
    configurations = {}
    for battle in battles:
        for side, model in (("a", battle.model_a), ("b", battle.model_b)):
            if battle.execution:
                info = battle.execution[side]
                configurations[model] = info
                metrics[model].append(info["latency_ms"])
            prompt = getattr(battle, f"prompt_tokens_{side}")
            completion = getattr(battle, f"completion_tokens_{side}")
            if prompt is not None and completion is not None:
                metrics[(model, "tokens")].append(prompt + completion)
            value = getattr(battle, f"cost_usd_{side}")
            if value is not None:
                costs[model].append(float(value))
            counts[model] += 1
            credits[model] += 1 if battle.result == side else 0.5 if battle.result == VoteResult.DRAW else 0
    rows = []
    for position, (rating, name) in enumerate(ratings, 1):
        measured = shared_costs.get(rating.arena_model_id, []) if shared_costs is not None else costs[rating.arena_model_id]
        rows.append(dict(rank=position, model_id=rating.arena_model_id, name=name, score=float(rating.rating), sample_count=rating.vote_count,
            win_rate=credits[rating.arena_model_id] / counts[rating.arena_model_id] if counts[rating.arena_model_id] else None,
            avg_cost_usd=sum(measured) / len(measured) if measured else None, cost_sample_count=len(measured),
            skill_name=skill.get("name"), setup_url=skill.get("url"), skill_download_available=bool(skill.get("snapshot_key")), download_url=None, submission_id=None))
        key = rating.arena_model_id
        if key in configurations:
            info = configurations[key]
            rows[-1].update(configuration_id=key, model_id=info["model_id"], harness=info["harness"],
                            skill_name=info["skill_name"], package_hash=info["package_hash"],
                            avg_latency_ms=sum(metrics[key])/len(metrics[key]))
        tokens = metrics[(key, "tokens")]
        if tokens:
            rows[-1]["avg_tokens"] = sum(tokens)/len(tokens)
    return rows, len(battles), max((b.voted_at for b in battles if b.voted_at), default=None)


def _ai_rows(db, evaluation, run_id=None):
    runs = db.query(AiRun).filter(AiRun.evaluation_id == evaluation.id, AiRun.status.in_(["completed", "budget_exhausted"]))
    if run_id:
        try:
            runs = runs.filter(AiRun.id == uuid.UUID(run_id))
        except ValueError:
            raise HTTPException(404, "AI run not found.") from None
    else:
        runs = runs.filter(AiRun.dataset_version == evaluation.dataset_version, AiRun.status == "completed")
    run = runs.order_by(AiRun.created_at.desc(), AiRun.id).first()
    if run is None:
        return [], 0, None, None
    comparisons = db.query(AiComparison).filter(AiComparison.run_id == run.id, AiComparison.status == "completed").order_by(AiComparison.sequence).all()
    ratings, counts, credits, costs = defaultdict(lambda: 1000.0), defaultdict(int), defaultdict(float), defaultdict(list)
    cost_samples = set()
    for comparison in comparisons:
        a, b = comparison.model_a, comparison.model_b
        ratings[a], ratings[b] = new_ratings(ratings[a], ratings[b], VoteResult(comparison.result), k_factor(counts[a]), k_factor(counts[b]))
        for model, side in ((a, "a"), (b, "b")):
            counts[model] += 1
            credits[model] += 1 if comparison.result == side else 0.5 if comparison.result == "draw" else 0
            usage = getattr(comparison, f"usage_{side}") or {}
            key = (comparison.input_id, model)
            if usage.get("cost_usd") is not None and key not in cost_samples:
                costs[model].append(float(usage["cost_usd"]))
                cost_samples.add(key)
    names = {model.id: model.display_name for model in db.query(ArenaModel).filter(ArenaModel.id.in_(list(counts)))}
    arena = db.get(ArenaChallenge, evaluation.arena_id) if evaluation.arena_id else None
    skill = (arena.skill_source or {}) if arena else {}
    ordered = sorted(counts, key=lambda model: (-ratings[model], -counts[model], names.get(model, model)))
    rows = [dict(rank=i, model_id=model, name=names.get(model, model), score=ratings[model], sample_count=counts[model],
                 win_rate=credits[model] / counts[model], avg_cost_usd=sum(costs[model]) / len(costs[model]) if costs[model] else None,
                 cost_sample_count=len(costs[model]), skill_name=skill.get("name"), setup_url=skill.get("url"), skill_download_available=bool(skill.get("snapshot_key")), download_url=None, submission_id=None) for i, model in enumerate(ordered, 1)]
    return rows, len(comparisons), run.completed_at, run


def _candidate_cost_complete(db, run):
    """Judge-only reuse does not establish the original answers' billing status."""
    seen = set()
    while run is not None:
        if run.id in seen:
            return False
        seen.add(run.id)
        if run.source_run_id is None:
            return run.cost_complete is True
        run = db.get(AiRun, run.source_run_id)
    return False


def _utc_iso(value):
    """Database timestamps are naive UTC; never send an ambiguous local time."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _case_count(db, evaluation, method, run=None):
    if run is not None:
        return len(run.inputs)
    number = evaluation.benchmark_dataset_version if method == "script" else evaluation.dataset_version
    size = dataset_size(db, evaluation.id, number)
    if size is not None:
        return size
    arena = db.get(ArenaChallenge, evaluation.arena_id) if evaluation.arena_id else None
    return arena.question_count if arena and method == "human" else None


def _human_coverage(rows, pool):
    # Ratings only exist after a first vote. Include unseen pool participants
    # and distinguish skill variants of the same underlying model.
    votes = {row.get("configuration_id") or row["model_id"]: row["sample_count"] for row in rows}
    for participant in pool:
        votes.setdefault(participant, 0)
    return dict(entry_count=len(votes), minimum_votes_per_model=MIN_HUMAN_VOTES,
                least_votes=min(votes.values(), default=0) if len(votes) >= 2 else 0)


def _result_summary(db, evaluation, method, rows, total, updated, run, run_id):
    """Describe the evidence actually shown, independently of publication state."""
    summary = dict(method=method, status="not_started", evaluated_at=None, date_kind=None,
                   has_results=bool(rows), entry_count=total if method == "script" else len(rows),
                   case_count=None, comparison_count=total if method != "script" else None,
                   completed_count=None, total_count=None)
    if method == "ai":
        # An active/newer attempt must not relabel an older completed board.
        # Without a board, report only this dataset's latest attempt (or the
        # explicitly requested run), never an unrelated historical result.
        evidence_run = run
        if evidence_run is None:
            query = db.query(AiRun).filter(AiRun.evaluation_id == evaluation.id)
            if run_id:
                query = query.filter(AiRun.id == uuid.UUID(run_id))
            else:
                query = query.filter(AiRun.dataset_version == evaluation.dataset_version)
            evidence_run = query.order_by(AiRun.created_at.desc(), AiRun.id).first()
        if evidence_run is not None:
            summary.update(
                status={"queued": "in_progress", "running": "in_progress", "budget_exhausted": "incomplete"}.get(evidence_run.status, evidence_run.status),
                completed_count=evidence_run.completed_pairs,
                total_count=evidence_run.total_pairs,
            )
            # A selected partial board has a genuine terminal evidence date,
            # but remains incomplete. A budget stop with no results has none.
            if run is not None and run.completed_at is not None and (
                run.status == "completed" or run.status == "budget_exhausted" and rows
            ):
                summary.update(evaluated_at=_utc_iso(run.completed_at), date_kind="completed")
        summary["case_count"] = _case_count(db, evaluation, method, evidence_run)
    elif method == "human":
        arena = db.get(ArenaChallenge, evaluation.arena_id) if evaluation.arena_id else None
        from service.arena_model_pool import pool_model_ids
        summary.update(_human_coverage(rows, pool_model_ids(db, arena.id) if arena else []))
        if arena and arena.status == ArenaChallengeStatus.CLOSED:
            summary["status"] = "completed" if summary["least_votes"] >= MIN_HUMAN_VOTES else "incomplete"
        elif total:
            summary["status"] = "in_progress"
        if total and updated is not None:
            summary.update(evaluated_at=_utc_iso(updated), date_kind="last_vote")
        summary["case_count"] = _case_count(db, evaluation, method)
    else:
        if rows:
            summary.update(status="completed", completed_count=total)
            # Match the ranked live submissions. Do not use editable challenge
            # or sync timestamps, and do not invent dates for historic scores.
            scored_at = db.query(func.max(Submission.scored_at)).filter(
                Submission.challenge_id == evaluation.benchmark_id,
                Submission.status == SubmissionStatus.COMPLETED,
                Submission.is_live,
            ).scalar()
            if scored_at is not None:
                summary.update(evaluated_at=_utc_iso(scored_at), date_kind="scored")
        elif evaluation.benchmark_id:
            attempts = db.query(Submission.status).filter(
                Submission.challenge_id == evaluation.benchmark_id, Submission.is_live,
            ).all()
            if any(status in (SubmissionStatus.PENDING, SubmissionStatus.PROCESSING) for (status,) in attempts):
                summary["status"] = "in_progress"
            elif any(status == SubmissionStatus.FAILED for (status,) in attempts):
                summary["status"] = "failed"
        summary["case_count"] = _case_count(db, evaluation, method)
    return summary


def result_summary_sort_key(summary, stable_id=""):
    """Shared catalogue/board priority, applied before any pagination."""
    summary = summary or {}
    has_results = summary.get("has_results", False)
    status = summary.get("status")
    group = 0 if has_results and status == "completed" else 1 if has_results else 2 if status == "in_progress" else 3
    moment = summary.get("evaluated_at")
    latest = -datetime.datetime.fromisoformat(moment.replace("Z", "+00:00")).timestamp() if moment else float("inf")
    return (group, latest, -(summary.get("comparison_count") or 0), -(summary.get("entry_count") or 0), stable_id)


def ranking(db, evaluation, user, method, *, run_id=None):
    if method not in evaluation.methods:
        raise HTTPException(422, "That evaluation does not use this method.")
    if not access.results_visible(db, evaluation, user):
        raise HTTPException(403, "These results are shared with the evaluation team.")
    label, higher, description, run = "Elo rating", True, "Higher Elo means stronger results in this evaluation. Win rate counts a tie as half a win; both-bad votes count as no win. Rankings with few votes are provisional.", None
    candidate_cost_complete, cost_note = None, None
    if method == "human":
        rows, total, updated = _human_rows(db, evaluation)
    elif method == "ai":
        rows, total, updated, run = _ai_rows(db, evaluation, run_id)
        description += " AI ratings are calculated separately from human votes. This table uses one run, with its fixed judges, rubric and dataset version."
        if run is not None:
            candidate_cost_complete = _candidate_cost_complete(db, run)
            if not candidate_cost_complete:
                for row in rows:
                    row["avg_cost_usd"] = None
                cost_note = INCOMPLETE_COST_NOTE
                description += " " + cost_note
    else:
        rows, total, updated = [], 0, None
        if evaluation.benchmark_id:
            board = read_leaderboard(db, evaluation.benchmark_id, limit=100)
            benchmark = db.get(Challenge, evaluation.benchmark_id)
            label, higher = board.scorer.label, board.scorer.direction == "higher_is_better"
            description = f"Ranked by {label}; {'higher' if higher else 'lower'} is better. Each row uses this benchmark's locked dataset and scorer. Cost evidence is not recorded for uploaded predictions."
            total = board.total
            updated = benchmark.updated_at
            tested_cases = dataset_size(db, evaluation.id, evaluation.benchmark_dataset_version)
            rows = [dict(rank=row.rank, model_id=row.preferred_model or str(row.submission_id), name=row.name,
                score=row.headline_metric, sample_count=tested_cases, win_rate=None, avg_cost_usd=None, cost_sample_count=0,
                skill_name=row.name if row.type == "skill" else None, download_url=row.download_url, submission_id=str(row.submission_id),
                setup_url=None, skill_download_available=False,
                submission_type=row.type.value, submitter=row.submitter) for row in board.rows]
    if not access.materials_visible(db, evaluation, user):
        for row in rows:
            row.update(download_url=None, setup_url=None, skill_download_available=False)
    return dict(evaluation_id=public_id(evaluation), method=method, metric_label=label, higher_is_better=higher,
                rows=rows, total_votes=total, updated_at=updated, description=description,
                result_summary=_result_summary(db, evaluation, method, rows, total, updated, run, run_id),
                candidate_cost_complete=candidate_cost_complete, cost_note=cost_note,
                run_id=str(run.id) if run else None, dataset_version=run.dataset_version if run else evaluation.benchmark_dataset_version if method == "script" else None,
                run_status=run.status if run else None, completed_pairs=run.completed_pairs if run else None,
                total_pairs=run.total_pairs if run else None, failed_pairs=run.failed_pairs if run else None,
                reference_mode=run.reference_mode if run else None, source_run_id=str(run.source_run_id) if run and run.source_run_id else None,
                answer_set_hash=run.answer_set_hash if run else None, answer_content_hash=run.answer_content_hash if run else None,
                judge_model_ids=run.judge_model_ids if run else [], rubric_version=run.rubric_version if run else None)


def _eligible(board):
    if not board["rows"]:
        return False
    if board["method"] != "human":
        return True
    # Standalone boards can supply just the participant rows. Catalogue boards
    # always include a summary that also covers never-rated participants.
    coverage = board.get("result_summary") or _human_coverage(board["rows"], ())
    return coverage["least_votes"] >= MIN_HUMAN_VOTES


def recommendations(board):
    rows = board["rows"]
    if not _eligible(board):
        return None, None
    def recommendation(row):
        return {**row, "metric_label": board["metric_label"], "method": board["method"]}
    top = recommendation(rows[0])
    value = None
    if (board["method"] == "human" or board["method"] == "ai" and board.get("candidate_cost_complete") is True) and rows[0]["sample_count"] >= 10:
        eligible = [row for row in rows if row["score"] >= rows[0]["score"] - 50 and row["sample_count"] >= 10
                    and row.get("cost_sample_count", 0) >= 10 and row["avg_cost_usd"] is not None]
        if len(eligible) >= 2:
            value = recommendation(min(eligible, key=lambda row: (row["avg_cost_usd"], -row["score"])))
    return top, value


def _paper(db, evaluation, user):
    from service import papers
    return papers.named(db, evaluation, user)


def scorer_choice(db, evaluation):
    """The Scorer of the attached benchmark, or the draft's choice before there is one."""
    benchmark = db.get(Challenge, evaluation.benchmark_id) if evaluation.benchmark_id else None
    if benchmark:
        return {"name": benchmark.scorer_name, "params": benchmark.scorer_params or {}}
    return evaluation.scorer


def question_stats(rows):
    """Planning totals without returning private prompts or reference answers."""
    return dict(count=len(rows), references=sum("reference" in row for row in rows),
                input_chars=sum(len(row["input"]) for row in rows),
                reference_chars=sum(len(row["reference"]) for row in rows if isinstance(row.get("reference"), str)))


def describe(db, evaluation, user, *, method=None, detail=False):
    can_manage = access.manages(evaluation, user)
    can_view = access.results_visible(db, evaluation, user)
    can_participate = access.participates(db, evaluation, user)
    arena = db.get(ArenaChallenge, evaluation.arena_id) if evaluation.arena_id else None
    owner = db.get(User, evaluation.owner_id)
    case_count = dataset_size(db, evaluation.id, evaluation.dataset_version)
    if getattr(evaluation, "_legacy_id", None) and arena:
        from service.arena_evaluators import may_battle
        can_participate = evaluation.status == "published" and may_battle(db, arena, user)
    top, value, cost_note, result_summary = None, None, None, None
    preview, method_results = None, None
    if can_view:
        boards = [ranking(db, evaluation, user, choice)
                  for choice in ([method] if method else evaluation.methods) if choice in evaluation.methods]
        if len(boards) > 1:
            method_results = [dict(method=item["method"], result_summary=item["result_summary"],
                                   leader=item["rows"][0]["name"] if _eligible(item) else None) for item in boards]
        if boards:
            # A provisional human board must not hide an eligible result from another method.
            eligible = [item for item in boards if _eligible(item)]
            board = min(eligible or boards, key=lambda item: result_summary_sort_key(item["result_summary"], item["method"]))
            top, value = recommendations(board)
            result_summary = board["result_summary"]
            cost_note = board.get("cost_note")
            # Same method and frozen run as the recommendation; no per-card requests.
            preview = dict(method=board["method"], metric_label=board["metric_label"],
                           higher_is_better=board["higher_is_better"], run_id=board["run_id"],
                           rows=[{key: row[key] for key in ("rank", "model_id", "name", "score", "skill_name", "configuration_id", "harness", "package_hash", "sample_count", "avg_latency_ms", "avg_tokens", "avg_cost_usd") if key in row and (key in ("rank", "model_id", "name", "score", "skill_name") or "configuration_id" in row)}
                                 for row in board["rows"][:3]])
    result = dict(id=public_id(evaluation), name=evaluation.name, description=evaluation.description,
                  source_details=getattr(evaluation, "source_details", None), task=evaluation.task,
                  # Names in each UI language, for a task or tags the app has no translation of.
                  task_names=terms.names(db, "task", evaluation.task) or None,
                  tag_names={tag: terms.names(db, "tag", tag) for tag in evaluation.tags if terms.names(db, "tag", tag)},
                  # The public username only: never the owner's id, real name or email.
                  publisher=owner.username if owner else None,
                  input_language=evaluation.input_language, output_language=evaluation.output_language, tags=evaluation.tags,
                  methods=evaluation.methods, participant_access=evaluation.participant_access, result_visibility=evaluation.result_visibility,
                  reference_mode=evaluation.reference_mode or "blind",
                  status=evaluation.status, arena_id=str(evaluation.arena_id) if evaluation.arena_id else None,
                  benchmark_id=str(evaluation.benchmark_id) if evaluation.benchmark_id else None,
                  can_manage=can_manage, can_participate=can_participate, can_view_results=can_view,
                  question_count=arena.question_count if arena else 0,
                  battle_count=arena.battle_count if arena and can_view else 0,
                  dataset_version=evaluation.dataset_version,
                  benchmark_dataset_version=evaluation.benchmark_dataset_version,
                  revision=evaluation.revision or 1, parent_id=str(evaluation.parent_id) if evaluation.parent_id else None,
                  dataset_case_count=case_count,
                  created_at=evaluation.created_at, updated_at=evaluation.updated_at,
                  top_performing=top, best_value=value, cost_note=cost_note, result_summary=result_summary,
                  ranking_preview=preview,
                  # Only where people and an AI judge grade the same answers:
                  # the progress of each, never added into one number.
                  method_results=method_results if evaluation.shared_answers else None,
                  shared_answers=bool(evaluation.shared_answers), answers_ready=evaluation.shared_run_id is not None,
                  paper=_paper(db, evaluation, user),
                  recommendation_note=f"{cost_note} {VALUE_NOTE}" if cost_note else VALUE_NOTE)
    if detail and can_manage:
        if case_count is not None and 'script' not in evaluation.methods and evaluation.status == 'draft':
            version = db.query(DatasetVersion).filter(DatasetVersion.evaluation_id == evaluation.id, DatasetVersion.version == evaluation.dataset_version).first()
            result['question_preview'] = question_stats(version.cases)
        result.update(configurations=evaluation.configurations, prompt=evaluation.prompt, skill_url=evaluation.skill_url, model_ids=evaluation.model_ids,
                      judge_model_ids=evaluation.judge_model_ids, rubric=evaluation.rubric, owner_id=evaluation.owner_id,
                      scorer=scorer_choice(db, evaluation))
    return result


def all_visible(db, user):
    persisted = db.query(Evaluation).order_by(Evaluation.created_at.desc()).all()
    arena_ids = {r.arena_id for r in persisted if r.arena_id}
    benchmark_ids = {r.benchmark_id for r in persisted if r.benchmark_id}
    result = [r for r in persisted if access.visible(db, r, user)]
    result.extend(legacy_arena(db, arena) for arena in db.query(ArenaChallenge).order_by(ArenaChallenge.created_at.desc()) if arena.id not in arena_ids)
    result.extend(legacy_benchmark(benchmark) for benchmark in db.query(Challenge).filter(Challenge.deleted_at.is_(None)).order_by(Challenge.created_at.desc()) if benchmark.id not in benchmark_ids)
    return result


def voted_arenas(db, user):
    """The arenas this person has cast at least one vote in."""
    rows = db.query(Battle.arena_challenge_id).filter(Battle.user_id == user.id, Battle.voted_at.isnot(None)).distinct()
    return {arena_id for arena_id, in rows}


def _when(value) -> float:
    """A time as seconds, for sorting; a time without a zone is UTC."""
    if isinstance(value, str):
        try:
            value = datetime.datetime.fromisoformat(value)
        except ValueError:
            return 0.0
    if not isinstance(value, datetime.datetime):
        return 0.0
    return (value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)).timestamp()


def list_evaluations(db, user, *, q=None, input_language=None, output_language=None, tags=None, task=None, method=None, mine=False, voted=False,
                     exclude=None, ranked_only=False, unranked_only=False, per_method=False, limit=100, offset=0, owned=False, sort=None, active=False):
    """``mine``: the evaluations the person manages (an administrator manages
    all). ``owned``: only those the person created. ``sort="updated"``: the
    most recently changed first, instead of results first. ``active``: leave
    out archived evaluations."""
    if (mine or owned) and user is None:
        raise HTTPException(401, "Sign in to see your evaluations.")
    if voted and user is None:
        raise HTTPException(401, "Sign in to see the evaluations you voted in.")
    arenas = voted_arenas(db, user) if voted else None
    tasks = set(task) if isinstance(task, (list, tuple, set)) else {task} if task else set()
    wanted_tags = {fold(tag.strip()) for tag in (tags if isinstance(tags, list) else (tags or "").split(",")) if tag.strip()}
    result = []
    for evaluation in all_visible(db, user):
        if exclude and public_id(evaluation) == exclude:
            continue
        if mine and not access.manages(evaluation, user):
            continue
        if owned and str(evaluation.owner_id) != str(user.id):
            continue
        if arenas is not None and evaluation.arena_id not in arenas:
            continue
        if not (mine or owned) and evaluation.status == "draft":
            continue
        if active and evaluation.status == "archived":
            continue
        if tasks and evaluation.task not in tasks or method and method not in evaluation.methods:
            continue
        if input_language and fold(evaluation.input_language) != fold(input_language):
            continue
        if output_language and fold(evaluation.output_language) != fold(output_language):
            continue
        if not wanted_tags.issubset({fold(t) for t in evaluation.tags}):
            continue
        named = [*terms.names(db, "task", evaluation.task).values(),
                 *(name for tag in evaluation.tags for name in terms.names(db, "tag", tag).values())]
        haystack = fold(" ".join([evaluation.name, evaluation.description, evaluation.task, *evaluation.tags, *named]))
        if q and not all(word in haystack for word in fold(q).split()):
            continue
        for choice in evaluation.methods if per_method and not method else [method]:
            item = describe(db, evaluation, user, method=choice)
            ranked = bool(item["top_performing"])
            if ranked_only and not ranked or unranked_only and ranked:
                continue
            result.append((choice or "", item))
    result.sort(key=lambda entry: (*result_summary_sort_key(entry[1]["result_summary"], entry[1]["id"]), entry[0]))
    if sort == "updated":
        # Stable: the same time keeps the order above.
        result.sort(key=lambda entry: _when(entry[1]["updated_at"] or entry[1]["created_at"]), reverse=True)
    return {"items": [item for _, item in result[offset:offset + limit]], "total": len(result)}


_ranked_tasks = {}
RANKED_TASKS_SECONDS = 300


def ranked_tasks(db, now):
    """Each task with at least one evaluation whose results a visitor
    without an account may see (the Find AI list), and how many. The same for every
    viewer, so one copy is kept for ``RANKED_TASKS_SECONDS``."""
    cached = _ranked_tasks.get("value")
    if cached and (now - cached[0]).total_seconds() < RANKED_TASKS_SECONDS:
        return cached[1]
    items = list_evaluations(db, None, ranked_only=True, limit=100000)["items"]
    counts = Counter(item["task"] for item in items if item["task"])
    value = {"items": [{"task": task, "count": count} for task, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))]}
    _ranked_tasks["value"] = (now, value)
    return value


def options(db, user):
    entries = all_visible(db, user)
    tags = sorted(set(DEFAULT_TAGS).union(*(set(e.tags) for e in entries)), key=fold)
    # Every built-in task, so Studio always offers them, then each other task
    # an evaluation the viewer can see uses. ``in_use`` says which ones have an
    # evaluation, for the filters; the frontend shows built-in tasks by their
    # translated names and ``label`` for the rest.
    labels = {item["id"]: item["label"] for item in TASKS}
    used = {entry.task for entry in entries if entry.task}
    tasks = [
        {"id": task, "label": labels.get(task) or terms.names(db, "task", task).get("en") or task.replace("_", " "),
         "built_in": task in labels, "in_use": task in used,
         **({} if task in labels else {"names": terms.names(db, "task", task), "can_edit": terms.editable(db, user, "task", task)})}
        for task in [*labels, *sorted(used - set(labels))]
    ]
    tasks.sort(key=lambda item: ({"question_answer": 0, "translation": 1}.get(item["id"], 2), fold(item["label"])))
    # Each tag's names in the UI languages, and whether this viewer may change them.
    tag_terms = {tag: {"names": terms.names(db, "tag", tag), "can_edit": terms.editable(db, user, "tag", tag)} for tag in tags}
    known_languages = {language["code"] for language in LANGUAGES}
    extra = {language for entry in entries for language in (entry.input_language, entry.output_language) if language and language not in known_languages}
    return {"tasks": tasks, "languages": LANGUAGES + [{"code": code, "label": code} for code in sorted(extra)], "tags": tags,
            "tag_terms": tag_terms, "methods": METHODS}
