"""Contributor-owned evaluations built on the existing operational engines."""
import csv
import hashlib
import io
import json
import uuid
from pathlib import PurePath

from fastapi import HTTPException
from sqlalchemy import func, or_

from models import ArenaChallenge, ArenaQuestion, Challenge, User
from models.arena_challenge import ArenaChallengeAccess, ArenaChallengeStatus, ArenaChallengeType
from models.arena_challenge_evaluator import ArenaChallengeEvaluator
from models.platform import CaseContribution, DatasetVersion, Evaluation, EvaluationMember, AiRun
from ports.object_storage import private_key
from schemas.arena_challenges import ArenaChallengeCreate, ArenaChallengeFromSkill
from service import configurations, arena_challenges, arena_model_pool, arena_skills
from service import platform_access as access
from service import platform_catalogue as catalogue
from service import platform_terms as terms
from service.challenge_data import validate_challenge_data, InvalidChallengeData
from service.challenge_dataset import build_dataset

MAX_CONTRIBUTION_BYTES = 2 * 1024 * 1024
MAX_CASES_PER_UPLOAD = 1000
MAX_DATASET_CASES = 10000


def both_grade(evaluation):
    """People and an AI judge grade this test: the same saved answers."""
    return {"human", "ai"} <= set(evaluation.methods)


def check_shared(db, evaluation, gateway):
    """What could never run is refused before a test with an AI judge starts,
    because its questions and AIs are fixed from then on."""
    if evaluation.shared_answers and (evaluation.configurations or evaluation.skill_url):
        raise HTTPException(422, "Skills can be tested by people only. Remove the skill or the AI judge.")
    current = dataset(db, evaluation)
    cases = current.cases if current else []
    if not cases:
        raise HTTPException(422, "Add the questions before you start: they are fixed from then on.")
    if any(not isinstance(case["input"], str) or len(case["input"]) > 2000 for case in cases):
        raise HTTPException(422, "Each question can have at most 2,000 characters.")
    if len({case["input"] for case in cases}) != len(cases):
        raise HTTPException(422, "Some questions are the same. Remove the copies.")
    from service.platform_ai import check_answer_cost, limits
    answers, most = len(cases) * len(evaluation.model_ids), limits()["max_unique_answers"]
    if answers > most:
        raise HTTPException(422, f"{len(cases)} questions for {len(evaluation.model_ids)} AIs make {answers} answers; the most is {most}. Choose fewer AIs or a shorter paper.")
    offered = arena_model_pool.offered_by_id(gateway, evaluation.model_ids + evaluation.judge_model_ids)
    unpriced = [model.name for model in offered.values()
                if not (model.prompt_price.is_finite() and model.completion_price.is_finite()) or min(model.prompt_price, model.completion_price) < 0]
    if unpriced:
        raise HTTPException(422, "No known price: " + ", ".join(unpriced) + ". Choose other AIs.")
    check_answer_cost(db, evaluation, cases, offered)


def create(db, body, user, now, *, commit=True):
    values = body.model_dump(exclude={"budget_usd"})
    evaluation = Evaluation(**values, owner_id=user.id, status="draft", created_at=now, updated_at=now, dataset_version=0)
    evaluation.shared_answers = both_grade(evaluation)
    configurations.validate(db, evaluation, user)
    db.add(evaluation)
    _name_terms(db, evaluation, user, now)
    import os
    if os.getenv("STUDIO_FUNDING") == "studio":
        from models.funding import Allocation
        db.flush()
        db.add(Allocation(evaluation_id=evaluation.id))
    if not commit:
        db.flush()
        return evaluation
    db.commit()
    db.refresh(evaluation)
    return evaluation


def patch(db, evaluation, body, user, now):
    evaluation = catalogue.stored(db, evaluation)
    db.refresh(evaluation, with_for_update=True)
    changes = body.model_dump(exclude_unset=True)
    if body.configurations:
        changes["configurations"] = body.model_dump()["configurations"]
    immutable = {"task", "input_language", "output_language", "methods", "prompt", "skill_url", "model_ids", "configurations"}
    if evaluation.status != "draft" and any(name in changes and changes[name] != getattr(evaluation, name) for name in immutable):
        raise HTTPException(409, "Published task, languages, methods, model pool and instructions are fixed. Create a new evaluation to compare a changed setup.")
    if evaluation.benchmark_id and "scorer" in changes and changes["scorer"] != catalogue.scorer_choice(db, evaluation):
        raise HTTPException(409, "The attached benchmark files were checked against its scoring method. Create a new evaluation to use another one.")
    nonnullable = {"name", "description", "task", "input_language", "output_language", "tags", "methods", "model_ids", "judge_model_ids", "participant_access", "result_visibility", "reference_mode"}
    if any(name in nonnullable and value is None for name, value in changes.items()):
        raise HTTPException(422, "Required fields cannot be null.")
    # A draft with its own benchmark holds a copy of the paper's questions, so
    # what happened to the paper since then does not matter to it.
    has_copy = bool(evaluation.benchmark_id) and set(changes.get("methods", evaluation.methods)) == set(evaluation.methods)
    for name, value in changes.items():
        if name in ("tags", "methods", "model_ids", "judge_model_ids") and value is not None:
            value = list(dict.fromkeys(value))
        setattr(evaluation, name, value)
    if evaluation.status == "draft":
        if evaluation.paper_id and changes.keys() & {"task", "input_language", "output_language", "methods", "reference_mode"}:
            _check_paper(db, evaluation, user, has_copy=has_copy)
        evaluation.shared_answers = both_grade(evaluation)
        configurations.validate(db, evaluation, user)
    if "task" in changes or "tags" in changes:
        _name_terms(db, evaluation, user, now)
    if evaluation.status == "draft" and evaluation.prompt and evaluation.skill_url:
        raise HTTPException(422, "Choose written instructions or an imported skill, not both.")
    if evaluation.arena_id:
        arena = db.get(ArenaChallenge, evaluation.arena_id)
        arena.name, arena.description = evaluation.name, evaluation.description[:300] or None
        arena.access = ArenaChallengeAccess.OPEN if evaluation.participant_access == "public" and "human" in evaluation.methods else ArenaChallengeAccess.EVALUATORS
        if evaluation.status == "archived":
            arena.status, arena.closed_at = ArenaChallengeStatus.CLOSED, now
    if evaluation.status == "archived":
        for run in db.query(AiRun).filter(AiRun.evaluation_id == evaluation.id, AiRun.status.in_(["queued", "running"])):
            run.cancel_requested = True
            if run.status == "queued":
                run.status, run.completed_at = "cancelled", now
    evaluation.updated_at = now
    db.commit()
    db.refresh(evaluation)
    return evaluation


def _check_paper(db, evaluation, user, *, has_copy=False):
    """A draft made from a paper keeps the paper's kind of work and languages,
    and only the ways of grading that its kind of answer allows. ``has_copy``:
    its questions are already copied for the same way of grading."""
    from models.platform import Paper
    from service import papers
    paper = db.get(Paper, evaluation.paper_id)
    if paper is None or paper.status != "active":
        return
    if (evaluation.task, evaluation.input_language, evaluation.output_language) != (paper.task, paper.input_language, paper.output_language):
        raise HTTPException(422, "The kind of work and the languages come from the exam paper.")
    if not has_copy:
        papers.check_methods(paper, evaluation.methods, catalogue.scorer_choice(db, evaluation), user)
    if evaluation.reference_mode == "reference" and not papers.grading(paper, user)["key_for_judge"]:
        raise HTTPException(422, "Only the paper's owner can show the correct answers to the AI judge, and every question needs one.")


def _name_terms(db, evaluation, user, now):
    """A task or tag typed straight into an evaluation (an older client, an
    import) gets a name row like one added through ``POST /platform/terms``."""
    terms.ensure(db, user, "task", evaluation.task, now)
    for tag in evaluation.tags or []:
        terms.ensure(db, user, "tag", tag, now)


def _add_arena_member(db, evaluation, user_id, actor_id, now):
    if evaluation.arena_id and db.get(ArenaChallengeEvaluator, (evaluation.arena_id, user_id)) is None:
        db.add(ArenaChallengeEvaluator(arena_challenge_id=evaluation.arena_id, user_id=user_id, added_by=actor_id, added_at=now))


def publish(db, evaluation, user, now, gateway, source, storage_factory):
    evaluation = catalogue.stored(db, evaluation)
    db.refresh(evaluation, with_for_update=True)
    if evaluation.status != "draft":
        raise HTTPException(409, "Only a draft can be published.")
    if len(evaluation.methods) != 1 and set(evaluation.methods) != {"human", "ai"}:
        raise HTTPException(422, "Choose people, an AI judge, or both. Grading by a program cannot be combined with them.")
    if "script" in evaluation.methods and not evaluation.benchmark_id:
        raise HTTPException(422, "Upload the benchmark inputs, private reference answers and scorer before publishing script scoring.")
    voting = any(method in evaluation.methods for method in ("human", "ai"))
    configurations.validate(db, evaluation, user)
    needs_models = not evaluation.configurations or "ai" in evaluation.methods
    if evaluation.configurations and not (evaluation.prompt or "").strip():
        raise HTTPException(422, "Provide shared instructions for human configurations.")
    if voting and ((needs_models and len(set(evaluation.model_ids)) < 2)
                   or not (evaluation.prompt and evaluation.prompt.strip() or evaluation.skill_url)):
        raise HTTPException(422, "Voting needs instructions (or a skill) and at least two different models.")
    if "ai" in evaluation.methods:
        if not evaluation.judge_model_ids or not (evaluation.rubric or "").strip():
            raise HTTPException(422, "AI voting needs at least one judge model and an evaluation rubric.")
        if set(evaluation.judge_model_ids) & set(evaluation.model_ids):
            raise HTTPException(422, "Choose independent judge models that are not contestants.")
    evaluation.shared_answers = both_grade(evaluation)
    if evaluation.shared_answers or evaluation.paper_id and "ai" in evaluation.methods:
        check_shared(db, evaluation, gateway)
    skill, snapshot_key, storage = None, None, None
    try:
        if voting and evaluation.arena_id is None:
            if evaluation.skill_url:
                skill = arena_skills.load_from_link(source, arena_skills.parse_link(evaluation.skill_url))
                storage = storage_factory()
            if "ai" in evaluation.methods:
                arena_model_pool.offered_by_id(gateway, evaluation.judge_model_ids)
            shared = dict(
                name=evaluation.name,
                type=ArenaChallengeType.TRANSLATION if evaluation.task == "translation" else ArenaChallengeType.QUESTION_ANSWER,
                source_language=evaluation.input_language, target_language=evaluation.output_language,
                description=evaluation.description[:300] or None,
                access=ArenaChallengeAccess.OPEN if evaluation.participant_access == "public" and "human" in evaluation.methods else ArenaChallengeAccess.EVALUATORS,
                model_ids=evaluation.model_ids,
            )
            fields = ArenaChallengeFromSkill(**shared) if skill else ArenaChallengeCreate(prompt=evaluation.prompt, configurations=evaluation.configurations, **shared)
            arena = arena_challenges.create(db, gateway, fields, user, now, skill=skill, storage=storage, commit=False)
            evaluation.arena_id = arena.id
            evaluation.prompt = arena.prompt
            snapshot_key = (arena.skill_source or {}).get("snapshot_key")
            _add_arena_member(db, evaluation, evaluation.owner_id, user.id, now)
            # The owner was just added and may also be listed as a reviewer.
            for member in db.query(EvaluationMember).filter(
                EvaluationMember.evaluation_id == evaluation.id, EvaluationMember.user_id != evaluation.owner_id
            ):
                _add_arena_member(db, evaluation, member.user_id, user.id, now)
            current = dataset(db, evaluation)
            if current and "human" in evaluation.methods:
                _append_arena_questions(db, evaluation, current.cases, user, now)
        evaluation.status = "published"
        evaluation.updated_at = now
        db.commit()
        db.refresh(evaluation)
    except Exception:
        db.rollback()
        if snapshot_key and storage:
            storage.delete(snapshot_key)
        raise
    return evaluation


def members(db, evaluation):
    rows = db.query(EvaluationMember, User).join(User, User.id == EvaluationMember.user_id).filter(EvaluationMember.evaluation_id == evaluation.id).order_by(User.username).all()
    return [{"user_id": member.user_id, "username": user.username, "created_at": member.created_at} for member, user in rows]


def find_user(db, body):
    """The registered user that a ``MemberAdd`` names."""
    if body.user_id:
        user = db.get(User, body.user_id)
    else:
        value = body.username_or_email.strip().lower()
        field = User.email if "@" in value else User.username
        matches = db.query(User).filter(func.lower(field) == value).limit(2).all()
        if len(matches) > 1:
            raise HTTPException(409, "This username matches more than one account. Ask the person for their full, unique registered email.")
        user = matches[0] if matches else None
    if user is None:
        raise HTTPException(404, "No registered user matches that account. Ask them to sign in first.")
    return user


def add_member(db, evaluation, body, actor, now):
    evaluation = catalogue.stored(db, evaluation)
    user = find_user(db, body)
    if db.get(EvaluationMember, (evaluation.id, user.id)) is not None:
        raise HTTPException(409, "That user is already on the team.")
    db.add(EvaluationMember(evaluation_id=evaluation.id, user_id=user.id, added_by=actor.id, created_at=now))
    _add_arena_member(db, evaluation, user.id, actor.id, now)
    db.commit()
    return members(db, evaluation)


def remove_member(db, evaluation, user_id):
    if user_id == evaluation.owner_id:
        raise HTTPException(422, "The evaluation owner always retains access.")
    member = db.get(EvaluationMember, (evaluation.id, user_id))
    if member is None:
        raise HTTPException(404, "Team member not found.")
    db.delete(member)
    if evaluation.arena_id:
        legacy = db.get(ArenaChallengeEvaluator, (evaluation.arena_id, user_id))
        if legacy:
            db.delete(legacy)
    db.commit()


def dataset(db, evaluation, version=None):
    return db.query(DatasetVersion).filter(DatasetVersion.evaluation_id == evaluation.id, DatasetVersion.version == (version or evaluation.dataset_version)).first()


QUESTION_TYPES = ("definition", "explanation", "debate", "quotation", "comparison", "other")
DIFFICULTIES = ("easy", "medium", "hard")
QUESTION_DETAIL_KEYS = ("text_reference", "topic", "question_type", "difficulty", "marks")
# What voters see under a question. Difficulty and marks stay with the
# evaluation's managers, like reference answers; models get none of these.
VOTER_DETAIL_KEYS = ("text_reference", "topic", "question_type")


def _question_details(row, position):
    """A case's optional details, from a "details" object or from flat
    columns of the same names (as a CSV gives them). None when there are none."""
    nested = row.get("details")
    if nested is not None and not isinstance(nested, dict):
        raise HTTPException(422, f"Case {position}'s details must be an object.")
    source = {**{key: row[key] for key in QUESTION_DETAIL_KEYS if key in row}, **(nested or {})}
    unknown = sorted(set(source) - set(QUESTION_DETAIL_KEYS))
    if unknown:
        raise HTTPException(422, f"Case {position}'s details have unknown fields: {', '.join(unknown)}. Use {', '.join(QUESTION_DETAIL_KEYS)}.")
    details = {}
    for key, value in source.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if key == "marks":
            try:
                marks = float(value) if not isinstance(value, bool) else None
            except (TypeError, ValueError):
                marks = None
            if marks is None or not 0 <= marks <= 1000:
                raise HTTPException(422, f"Case {position}'s marks must be a number from 0 to 1,000.")
            details[key] = int(marks) if marks.is_integer() else marks
            continue
        if not isinstance(value, str):
            raise HTTPException(422, f"Case {position}'s {key} must be text.")
        value = value.strip()
        if key == "question_type" and value not in QUESTION_TYPES:
            raise HTTPException(422, f"Case {position}'s question_type must be one of {', '.join(QUESTION_TYPES)}.")
        if key == "difficulty" and value not in DIFFICULTIES:
            raise HTTPException(422, f"Case {position}'s difficulty must be one of {', '.join(DIFFICULTIES)}.")
        if len(value) > 200:
            raise HTTPException(422, f"Case {position}'s {key} must be at most 200 characters.")
        details[key] = value
    return details or None


def _without_details(case):
    return {key: value for key, value in case.items() if key != "details"}


def voter_details(case):
    """The part of a case's details that voters see, or None."""
    shown = {key: value for key, value in (case.get("details") or {}).items() if key in VOTER_DETAIL_KEYS}
    return shown or None


def parse_cases(content: bytes, filename: str | None, *, voting=False, max_bytes=MAX_CONTRIBUTION_BYTES):
    if not content or len(content) > max_bytes:
        raise HTTPException(422, f"Upload a nonempty file of at most {max_bytes // (1024 * 1024)} MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, "Use a UTF-8 text, CSV or JSONL file.") from None
    suffix = PurePath(filename or "cases.txt").suffix.lower()
    if suffix not in (".jsonl", ".json", ".csv", ".txt", ".md", ""):
        raise HTTPException(422, "Use a .jsonl, .json, .csv or .txt file.")
    try:
        if suffix == ".csv":
            rows = list(csv.DictReader(io.StringIO(text)))
        elif suffix == ".json":
            rows = json.loads(text)
            if not isinstance(rows, list):
                raise ValueError("The JSON file must contain an array.")
        elif suffix == ".jsonl":
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            rows = [{"input": line} for line in text.splitlines() if line.strip()]
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, f"The file is not valid {suffix or 'text'}: {str(exc)[:160]}") from None
    if not rows or len(rows) > MAX_CASES_PER_UPLOAD:
        raise HTTPException(422, "Upload between 1 and 1,000 cases at a time.")
    cases = []
    for position, row in enumerate(rows, 1):
        if isinstance(row, str):
            row = {"input": row}
        if not isinstance(row, dict):
            raise HTTPException(422, f"Case {position} must be an object or text.")
        value = row.get("input", row.get("text", row.get("question")))
        if not isinstance(value, str) or not value.strip() or len(value) > (2000 if voting else 20000):
            raise HTTPException(422, f"Case {position} needs nonempty input text, at most {2000 if voting else 20000} characters.")
        identifier = str(row.get("id") or hashlib.sha256(value.encode()).hexdigest()[:24])
        if len(identifier) > 100:
            raise HTTPException(422, f"Case {position}'s id is too long.")
        item = {"id": identifier, "input": value}
        reference = row.get("reference", row.get("expected_answer"))
        if reference is not None:
            if voting and (not isinstance(reference, str) or not reference.strip() or len(reference) > 32000):
                raise HTTPException(422, f"Case {position}'s reference must be nonempty text of at most 32,000 characters.")
            item["reference"] = reference
        # Source attribution and translation provenance remain private evidence;
        # only id/input are ever sent to contestants or exported as inputs.
        if "metadata" in row:
            metadata = row["metadata"]
            try:
                valid = isinstance(metadata, dict) and len(json.dumps(metadata, ensure_ascii=False, allow_nan=False).encode()) <= 32000
            except (TypeError, ValueError):
                valid = False
            if not valid:
                raise HTTPException(422, f"Case {position}'s metadata must be a JSON object of at most 32 KB.")
            item["metadata"] = metadata
        details = _question_details(row, position)
        if details:
            item["details"] = details
        if "tags" in row:
            tags = row["tags"]
            if not isinstance(tags, list) or len(tags) > 30 or any(not isinstance(tag, str) or not tag.strip() or len(tag) > 80 for tag in tags):
                raise HTTPException(422, f"Case {position}'s tags must contain at most 30 nonempty labels of 80 characters each.")
            item["tags"] = list(dict.fromkeys(tag.strip() for tag in tags))
        cases.append(item)
    if len({case["id"] for case in cases}) != len(cases):
        raise HTTPException(422, "Case ids must be unique in the file.")
    return cases


def _questions_open(evaluation):
    if evaluation.shared_answers and evaluation.status == "published":
        raise HTTPException(409, "The questions of this test are fixed, because people and the AI judge grade the same answers. Start a new test to change them.")


def contribute(db, evaluation, content, filename, note, user, now):
    if evaluation.status == "archived":
        raise HTTPException(409, "This evaluation is archived.")
    _questions_open(evaluation)
    if not access.manages(evaluation, user) and not access.participates(db, evaluation, user):
        raise HTTPException(403, "This evaluation accepts contributions from its team.")
    evaluation = catalogue.stored(db, evaluation)
    cases = parse_cases(content, filename, voting=bool(set(evaluation.methods) & {"human", "ai"}))
    contribution = CaseContribution(evaluation_id=evaluation.id, user_id=user.id,
        filename=PurePath(filename).name[:180] if filename else None, note=note[:3000], cases=cases, status="pending", created_at=now)
    db.add(contribution)
    db.commit()
    return contribution


def contribution_read(contribution):
    return dict(id=str(contribution.id), evaluation_id=str(contribution.evaluation_id), status=contribution.status,
        filename=contribution.filename, note=contribution.note, cases=contribution.cases, case_count=len(contribution.cases),
        review_note=contribution.review_note, reviewed_at=contribution.reviewed_at, dataset_version=contribution.dataset_version,
        created_at=contribution.created_at)


def _append_arena_questions(db, evaluation, cases, actor, now):
    if not evaluation.arena_id or "human" not in evaluation.methods:
        return
    existing = db.query(ArenaQuestion).filter(ArenaQuestion.arena_challenge_id == evaluation.arena_id).all()
    by_text = {q.text: q for q in existing}
    number = max((q.number for q in existing), default=0)
    for case in cases:
        if not isinstance(case["input"], str) or len(case["input"]) > 2000:
            continue
        details = voter_details(case)
        if case["input"] in by_text:
            # A newer version of a question already there may add or change
            # its details; the question itself, and its Battles, stay.
            question = by_text[case["input"]]
            if details and question.details != details:
                question.details = details
            continue
        number += 1
        question = ArenaQuestion(arena_challenge_id=evaluation.arena_id, number=number, text=case["input"],
                                 details=details, added_by=actor.id, added_at=now)
        by_text[case["input"]] = question
        db.add(question)


def _case_files(cases):
    inputs = "".join(json.dumps({key: case[key] for key in ("id", "input", "media") if key in case}, ensure_ascii=False) + "\n" for case in cases).encode()
    references = "".join(json.dumps({"id": case["id"], "reference": case.get("reference")}, ensure_ascii=False) + "\n" for case in cases).encode()
    return inputs, references


def _benchmark_cases(storage, benchmark):
    references = {str(row["id"]): row["reference"] for row in (json.loads(line) for line in storage.get(benchmark.ground_truth_key).decode("utf-8-sig").splitlines() if line.strip())}
    return [{**row, "id": str(row["id"]), "reference": references.get(str(row["id"]))} for row in (json.loads(line) for line in storage.get(benchmark.inputs_key).decode("utf-8-sig").splitlines() if line.strip())]


def review_contribution(db, contribution, review, actor, now, storage_factory=None):
    evaluation = db.get(Evaluation, contribution.evaluation_id, with_for_update=True)
    if not access.manages(evaluation, actor):
        raise HTTPException(403, "Only the evaluation owner or an administrator can review cases.")
    db.refresh(contribution, with_for_update=True)
    if contribution.status != "pending":
        raise HTTPException(409, "This contribution has already been reviewed.")
    if evaluation.status == "archived":
        raise HTTPException(409, "This evaluation is archived.")
    if review.decision == "accepted":
        _questions_open(evaluation)
        old = dataset(db, evaluation)
        benchmark = db.get(Challenge, evaluation.benchmark_id) if evaluation.benchmark_id else None
        storage = storage_factory() if benchmark and storage_factory else None
        cases = list(old.cases) if old else _benchmark_cases(storage, benchmark) if benchmark and storage else []
        by_id = {case["id"]: case for case in cases}
        additions, detailed = [], {}
        for case in contribution.cases:
            if case["id"] in by_id:
                existing = by_id[case["id"]]
                if existing == case:
                    continue
                if _without_details(existing) != _without_details(case):
                    raise HTTPException(409, "A case id already has different content. Use a new id so earlier dataset versions remain reproducible.")
                # Only its details differ. Details say where a question comes
                # from and are never measured, so the new version gets them;
                # earlier versions keep their own copy. A case without details
                # leaves the existing ones alone.
                if case.get("details"):
                    detailed[case["id"]] = case
                continue
            additions.append(case)
            by_id[case["id"]] = case
        if not additions and not detailed:
            raise HTTPException(409, "All these cases are already in the current dataset.")
        cases = [detailed.get(case["id"], case) for case in cases]
        if len(cases) + len(additions) > MAX_DATASET_CASES:
            raise HTTPException(422, "This evaluation has reached the 10,000-case limit.")
        if evaluation.reference_mode == "reference" and any(not isinstance(case.get("reference"), str) or not case["reference"].strip() for case in additions):
            raise HTTPException(422, "Reference-based AI voting needs a human reference answer for every accepted question. Include a reference field.")
        if "script" in evaluation.methods:
            if any(case.get("reference") is None for case in additions):
                raise HTTPException(422, "Script-scoring cases need reference answers before acceptance. Include a reference column or field.")
            if benchmark and storage:
                candidate_inputs, candidate_refs = _case_files(cases + additions)
                archive = io.BytesIO(storage.get(benchmark.media_archive_key)) if benchmark.media_archive_key else None
                try:
                    validate_challenge_data(inputs=candidate_inputs, ground_truth=candidate_refs, scorer_name=benchmark.scorer_name,
                        scorer_params=json.dumps(benchmark.scorer_params), media_archive=archive)
                except InvalidChallengeData as exc:
                    raise HTTPException(422, {"message": "These cases do not match this benchmark's scorer.", "errors": [error.to_dict() for error in exc.errors]}) from None
        evaluation.dataset_version += 1
        db.add(DatasetVersion(evaluation_id=evaluation.id, version=evaluation.dataset_version,
            cases=cases + additions, created_by=actor.id, created_at=now))
        # Locked script benchmarks remain byte-for-byte unchanged. These cases
        # are the reviewed source for the next benchmark version, not retroactive
        # changes to already ranked predictions.
        _append_arena_questions(db, evaluation, [*detailed.values(), *additions], actor, now)
        contribution.dataset_version = evaluation.dataset_version
    contribution.status, contribution.review_note = review.decision, review.note
    contribution.reviewed_by, contribution.reviewed_at = actor.id, now
    evaluation.updated_at = now
    db.commit()
    return contribution


def next_version(db, evaluation, user, now, storage_factory):
    """Fork reviewed cases into a draft. Existing data, scores and votes stay fixed."""
    evaluation = catalogue.stored(db, evaluation)
    current = dataset(db, evaluation)
    if current is None:
        raise HTTPException(422, "Accept test cases before creating the next version.")
    existing = db.query(Evaluation).filter(Evaluation.parent_id == evaluation.id, Evaluation.source_dataset_version == current.version).first()
    if existing:
        return existing
    new = Evaluation(owner_id=user.id, parent_id=evaluation.id, source_dataset_version=current.version,
        revision=(evaluation.revision or 1) + 1, name=evaluation.name,
        description=evaluation.description, source_details=evaluation.source_details, source_keys=evaluation.source_keys, task=evaluation.task, input_language=evaluation.input_language,
        output_language=evaluation.output_language, tags=evaluation.tags, methods=evaluation.methods,
        participant_access=evaluation.participant_access, result_visibility=evaluation.result_visibility,
        status="draft", prompt=None if evaluation.skill_url else evaluation.prompt, skill_url=evaluation.skill_url,
        configurations=evaluation.configurations, model_ids=evaluation.model_ids, judge_model_ids=evaluation.judge_model_ids, rubric=evaluation.rubric,
        reference_mode=evaluation.reference_mode, paper_id=evaluation.paper_id, paper_version=evaluation.paper_version,
        shared_answers=evaluation.shared_answers,
        dataset_version=0, created_at=now, updated_at=now)
    db.add(new)
    db.flush()
    import os
    if os.getenv("STUDIO_FUNDING") == "studio":
        from models.funding import Allocation
        db.add(Allocation(evaluation_id=new.id))
    for member in db.query(EvaluationMember).filter(EvaluationMember.evaluation_id == evaluation.id):
        db.add(EvaluationMember(evaluation_id=new.id, user_id=member.user_id, added_by=user.id, created_at=now))
    if "script" in evaluation.methods:
        benchmark = db.get(Challenge, evaluation.benchmark_id) if evaluation.benchmark_id else None
        if benchmark is None:
            raise HTTPException(422, "Configure the original benchmark's scorer first.")
        if any(case.get("reference") is None for case in current.cases):
            raise HTTPException(422, "Every script-scoring case needs a reference answer for the next benchmark version.")
        storage = storage_factory()
        inputs, references = _case_files(current.cases)
        archive = io.BytesIO(storage.get(benchmark.media_archive_key)) if benchmark.media_archive_key else None
        return configure_benchmark(db, new, user, now, storage, category_id=benchmark.category_id,
            scorer_name=benchmark.scorer_name, scorer_params=json.dumps(benchmark.scorer_params), inputs=inputs,
            ground_truth=references, media_archive=archive, case_snapshot=current.cases)
    new.dataset_version = 1
    db.add(DatasetVersion(evaluation_id=new.id, version=1, cases=current.cases, created_by=user.id, created_at=now))
    db.commit()
    return new


def configure_benchmark(db, evaluation, user, now, storage, *, category_id, scorer_name, scorer_params, inputs, ground_truth, media_archive=None, max_media_bytes=100 * 1024 * 1024, case_snapshot=None):
    from models import Category
    from routers.challenge import repo_name_for
    evaluation = catalogue.stored(db, evaluation)
    db.refresh(evaluation, with_for_update=True)
    if evaluation.status != "draft" or evaluation.benchmark_id:
        raise HTTPException(409, "A benchmark is configured once on a draft. Create a new evaluation to change its locked test data.")
    if "script" not in evaluation.methods:
        raise HTTPException(422, "Select Script scoring for this evaluation first.")
    if db.get(Category, category_id) is None:
        raise HTTPException(422, "Choose an existing task category.")
    if len(inputs) > 10 * 1024 * 1024 or len(ground_truth) > 10 * 1024 * 1024:
        raise HTTPException(422, "Inputs and reference files must each be at most 10 MB.")
    try:
        validated = validate_challenge_data(inputs=inputs, ground_truth=ground_truth, scorer_name=scorer_name,
            scorer_params=scorer_params, media_archive=media_archive, max_media_archive_bytes=max_media_bytes)
    except InvalidChallengeData as exc:
        raise HTTPException(422, {"message": "Invalid benchmark files.", "errors": [error.to_dict() for error in exc.errors]}) from None
    references = {str(row["id"]): row["reference"] for row in (json.loads(line) for line in ground_truth.decode("utf-8-sig").splitlines() if line.strip())}
    cases = case_snapshot if case_snapshot is not None else [
        {**row, "id": str(row["id"]), "reference": references.get(str(row["id"]))}
        for row in (json.loads(line) for line in inputs.decode("utf-8-sig").splitlines() if line.strip())]
    inputs, _ = _case_files(cases)
    identifier = uuid.uuid4()
    # Every platform file is private at rest, even when participation is
    # public. Downloads go through the permission-checked API. Never copy a
    # team's inputs, skills or results to public S3/GitHub prefixes.
    keys = {"inputs_key": private_key("platform", str(identifier), "inputs.jsonl"),
            "ground_truth_key": private_key("platform", str(identifier), "ground_truth.jsonl"),
            "dataset_key": private_key("platform", str(identifier), "dataset.zip")}
    if media_archive:
        keys["media_archive_key"] = private_key("platform", str(identifier), "media.zip")
    try:
        storage.put(keys["inputs_key"], inputs, "application/jsonl")
        storage.put(keys["ground_truth_key"], ground_truth, "application/jsonl")
        if media_archive:
            media_archive.seek(0)
            storage.put(keys["media_archive_key"], media_archive, "application/zip")
            media_archive.seek(0)
        archive = io.BytesIO()
        build_dataset(archive, inputs=inputs, scorer=validated, media_archive=media_archive)
        archive.seek(0)
        storage.put(keys["dataset_key"], archive, "application/zip")
        # Preserve the user's display name in Evaluation; the original
        # Challenge requires a globally unique title and repository slug.
        title = f"{evaluation.name} · {identifier.hex[:8]}"
        benchmark = Challenge(id=identifier, title=title, category_id=category_id, created_by=user.id,
            description=evaluation.description, status="active", repo_name=repo_name_for(title, identifier), **keys)
        benchmark.apply_scorer(validated)
        benchmark.queue_sync()
        db.add(benchmark)
        db.flush()
        evaluation.benchmark_id = identifier
        evaluation.dataset_version += 1
        db.add(DatasetVersion(evaluation_id=evaluation.id, version=evaluation.dataset_version, cases=cases, created_by=user.id, created_at=now))
        evaluation.benchmark_dataset_version = evaluation.dataset_version
        evaluation.updated_at = now
        db.commit()
    except Exception:
        db.rollback()
        for key in keys.values():
            storage.delete(key)
        raise
    return evaluation
