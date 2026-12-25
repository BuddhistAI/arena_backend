"""Exam papers: questions, with or without the correct answers.

A paper says nothing about AIs, grading or cost. A test copies its questions
(``fill_test``), so a later change of the paper never changes a test.

The correct answers belong to the paper's owner: only the owner and
administrators read them, and only their tests may use them (a program, or an
AI judge that is given the correct answer). A test that somebody else makes
from a shared paper is saved without them.

A paper of page images or recordings may be saved before its correct texts
exist (design: arena_frontend docs/designs/2026-12-24-papers-without-correct-text.md).
No test can start with it until every test example has its text. An example
marked ``"set": "practice"`` never goes into a test, and neither does one
marked ``"unclear": true``: a person could not understand it.
"""
import copy
import csv
import io
import json
import logging
import shutil
import tempfile
import zipfile
from pathlib import PurePath

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import defer

from models import Category, Challenge, User
from models.platform import DatasetVersion, Evaluation, Paper, PaperVersion
from models.user import ADMIN_ROLE
from ports.object_storage import private_key
from service import media_files, platform_access as access, platform_evaluations as evaluations, platform_terms as terms
from service.platform_catalogue import LANGUAGES
from service.challenge_data import InvalidChallengeData, check_media_archive, validate_challenge_data

logger = logging.getLogger(__name__)

TASKS = {"written": "question_answer", "translations": "translation", "letters": "question_answer",
         "pages": "ocr", "recordings": "transcription"}
"""The kind of work of each kind of paper; "other" names its own."""

CATEGORIES = {"translation": ("MT", "Translation"), "transcription": ("STT", "ASR"), "ocr": ("OCR",),
              "question_answer": ("MCQ", "QA"), "other": ("Other",)}
"""The category names of each kind of work; the first is for a new category."""

PROGRAM_ONLY = {"letters": "mcq_accuracy", "pages": "cer", "recordings": "cer"}
"""The kinds only a program can grade, with the program."""

MEDIA_KINDS = {"pages", "recordings"}
"""The kinds with files, whose correct texts may come later."""

ANSWER_KINDS = {"written", "translations"}
"""The kinds whose answers experts grade one by one (``service.grades``)."""

PRACTICE, TEST = "practice", "test"
MAX_PAPERS = 200
MAX_QUESTIONS_BYTES = 10 * 1024 * 1024
GEMBA = "gemba_da"

QUESTION = ("input", "question", "text")
ANSWER = ("reference", "expected_answer", "correct_answer", "answer")
MEDIA = ("media", "file", "file_name", "filename")
SET = ("set",)


def manages(paper, user):
    return user is not None and (user.role == ADMIN_ROLE or paper.owner_id == user.id)


def readable(paper, user):
    return paper.status == "active" and (paper.access == "public" or manages(paper, user))


def lookup(db, identifier, user, *, manage=False, lock=False):
    paper = db.get(Paper, identifier, with_for_update=True if lock else None)
    if paper is None or not readable(paper, user):
        raise HTTPException(404, "This paper does not exist or is private.")
    if manage and not manages(paper, user):
        raise HTTPException(403, "Only the owner of this paper can change it.")
    return paper


def _named(row, names):
    """The first of these columns that ``row`` has, whatever its case or spaces."""
    for key, value in row.items():
        if isinstance(key, str) and key.strip().lower().replace(" ", "_") in names and value not in (None, ""):
            return value
    return None


def _rows(content, filename):
    if not content or len(content) > MAX_QUESTIONS_BYTES:
        raise HTTPException(422, "Upload a nonempty file of at most 10 MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, "Save the file as UTF-8 text, CSV or JSONL.") from None
    suffix = PurePath(filename or "questions.txt").suffix.lower()
    try:
        if suffix in (".csv", ".tsv"):
            rows = list(csv.DictReader(io.StringIO(text), delimiter="\t" if suffix == ".tsv" else ","))
        elif suffix == ".json":
            rows = json.loads(text)
            if not isinstance(rows, list):
                raise ValueError("the file must contain a list")
        elif suffix == ".jsonl":
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        elif suffix in (".txt", ".md", ""):
            rows = [{"input": line.strip()} for line in text.splitlines() if line.strip()]
        else:
            raise HTTPException(422, "Use a .csv, .tsv, .jsonl, .json or .txt file.")
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, f"The file is not valid {suffix[1:]}: {str(exc)[:160]}") from None
    return [{"input": row} if isinstance(row, str) else row for row in rows]


def _choices(row):
    """Answer choices in their own columns A, B, C...: lines of the question."""
    columns = {key.strip().upper(): value for key, value in row.items() if isinstance(key, str) and len(key.strip()) == 1}
    return [f"{letter}. {str(columns[letter]).strip()}" for letter in "ABCDEFGH" if str(columns.get(letter) or "").strip()]


def _refuse_copies(values):
    seen = {}
    for number, value in enumerate(values, 1):
        if isinstance(value, str) and value in seen:
            raise HTTPException(422, f"Questions {seen[value]} and {number} are the same. Remove one of them.")
        if isinstance(value, str):
            seen[value] = number


def _media_row(row, number):
    """The file, the correct text and the set that a row of page images or
    recordings names; None for each that is empty."""
    if not isinstance(row, dict):
        raise HTTPException(422, f"Row {number} must be an object.")
    media, answer, chosen = (_named(row, names) for names in (MEDIA, ANSWER, SET))
    if not isinstance(media, str):
        raise HTTPException(422, f'Row {number} needs the name of its file, in the column "file".')
    if isinstance(answer, str) and not answer.strip():
        answer = None
    if isinstance(chosen, str):
        chosen = chosen.strip().lower() or None
    if chosen not in (None, PRACTICE, TEST):
        raise HTTPException(422, f'Row {number}: write practice or test in the column "set".')
    return media, answer, chosen


def _with_set(case, chosen):
    """Only practice is stored: a case that says nothing is for the test."""
    case = {key: value for key, value in case.items() if key != "set"}
    return {**case, "set": PRACTICE} if chosen == PRACTICE else case


def test_cases(cases):
    """The examples that count: all but those for practice and those that
    cannot be understood."""
    return [case for case in cases if case.get("set") != PRACTICE and not case.get("unclear")]


def parse(kind, task, content, filename):
    """The questions of an uploaded or pasted file, each problem named with
    its number."""
    rows = _rows(content, filename)
    prepared = []
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise HTTPException(422, f"Question {number} must be an object or text.")
        item = {key: row[key] for key in ("id", "metadata", "details", "tags", *evaluations.QUESTION_DETAIL_KEYS)
                if row.get(key) not in (None, "")}
        media = chosen = None
        question, answer = _named(row, QUESTION), _named(row, ANSWER)
        if kind in MEDIA_KINDS:
            media, answer, chosen = _media_row(row, number)
            question = question or media
        if kind == "letters" and isinstance(question, str):
            question = "\n".join([question, *_choices(row)])
        item["input"] = question
        if answer is not None:
            item["reference"] = answer
        elif kind in PROGRAM_ONLY and kind not in MEDIA_KINDS:
            raise HTTPException(422, f'Row {number} needs the correct answer, in the column "answer".')
        prepared.append((item, media, chosen))
    # Only cutting a text into parts needs whole passages and structured
    # answers; every other kind can also be graded by people.
    text_only = task != "segmentation" and kind not in PROGRAM_ONLY
    # The same instruction may stand next to every image or recording.
    if kind not in PROGRAM_ONLY:
        _refuse_copies([item["input"] for item, _, _ in prepared])
    elif kind in MEDIA_KINDS:
        _refuse_copies([media for _, media, _ in prepared])
    for number, (item, _, _) in enumerate(prepared, 1):
        if kind in PROGRAM_ONLY:
            item.setdefault("id", str(number))
    body = json.dumps([item for item, _, _ in prepared], ensure_ascii=False).encode()
    cases = evaluations.parse_cases(body, "questions.json", voting=text_only, max_bytes=2 * MAX_QUESTIONS_BYTES)
    for case, (_, media, _) in zip(cases, prepared):
        if media:
            case["media"] = media
    return [_with_set(case, chosen) for case, (_, _, chosen) in zip(cases, prepared)]


def _answered(case):
    return case.get("reference") not in (None, "")


KEY_DETAILS = ("accepted", "guide", "made_from")
"""What a confirmed answer adds to its case: every accepted answer with its
tradition, the grading guide, and for multiple choice the AI behind each
choice. Private like the correct answer."""


def with_guide(case):
    """The case for a test. Whoever may read its correct answer there also
    needs the other accepted answers and the guide, so they become one text.
    A program compares with one answer, so its tests do not use this."""
    accepted, guide = case.get("accepted") or [], case.get("guide") or {}
    if len(accepted) < 2 and not any(guide.values()):
        return case
    parts = [f"Correct answer{' (' + entry['tradition'] + ')' if entry['tradition'] else ''}: {entry['text']}" for entry in accepted]
    for name, title in (("must", "A correct answer must say"), ("wrong", "Mistakes that make it wrong"), ("sources", "Sources")):
        if guide.get(name):
            parts.append(title + ":\n" + "\n".join(f"- {point}" for point in guide[name]))
    return {**case, "reference": "\n\n".join(parts)[:32000]}


def has_key(cases):
    """Whether every example that counts has its correct answer."""
    counted = test_cases(cases)
    return bool(counted) and all(_answered(case) for case in counted)


def facts(paper):
    """What lists and the grading rules need to know about the cases."""
    counted = test_cases(paper.cases)
    return {"count": len(paper.cases), "has_key": has_key(paper.cases),
            "answered": sum(_answered(case) for case in counted), "unclear": sum(bool(case.get("unclear")) for case in paper.cases),
            "practice": sum(case.get("set") == PRACTICE and not case.get("unclear") for case in paper.cases),
            "text_key": all(isinstance(case.get("reference"), str) for case in paper.cases),
            "short": all(len(case["input"]) <= 2000 for case in paper.cases), "program": _program(paper)}


def _counts(known):
    """How many examples count and have their correct answer, and how many are
    for practice. Papers saved before had no practice, and those with files
    had every text."""
    return {"answered_count": known.get("answered", known.get("count", 0) if known.get("has_key") else 0),
            "practice_count": known.get("practice", 0), "unclear_count": known.get("unclear", 0)}


def program(paper):
    """The program that grades this paper as ``(name, params)``; None when
    none can."""
    return paper.facts.get("program")


def _program(paper):
    if not has_key(paper.cases):
        return None
    if paper.kind in PROGRAM_ONLY:
        name = PROGRAM_ONLY[paper.kind]
    elif paper.kind == "other" and paper.task == "text_correction":
        name = "cer"
    elif paper.kind == "other" and paper.task == "segmentation":
        parts = [part for case in paper.cases if isinstance(case["reference"], list) for part in case["reference"]]
        if not all(isinstance(case["reference"], list) for case in paper.cases):
            return None
        name = "toc" if parts and all(isinstance(part, dict) and "depth" in part for part in parts) else "span_f1"
    else:
        return None
    return name, {"language": paper.output_language or "bo"} if name == "cer" else {}


def grading(paper, user):
    """Who can grade a test that ``user`` makes from this paper."""
    owner = manages(paper, user)
    known = paper.facts
    readable_by_people = paper.kind not in PROGRAM_ONLY and bool(known.get("short"))
    return {
        "human": readable_by_people,
        "ai": readable_by_people,
        "program": owner and program(paper) is not None,
        # An AI judge that scores each sent-in translation against the key.
        "gemba": owner and paper.kind == "translations" and bool(known.get("has_key")),
        # Whether an AI judge may be given the correct answers.
        "key_for_judge": owner and readable_by_people and bool(known.get("has_key") and known.get("text_key")),
    }


def _task(body):
    task = TASKS.get(body.kind) or body.task
    if not task:
        raise HTTPException(422, "Choose the kind of work.")
    return task


def _check_files(paper, media, max_media_bytes):
    """The files a program will read must be complete now, not when a test is made."""
    if media is not None and paper.kind not in MEDIA_KINDS:
        raise HTTPException(422, "Only papers of page images or recordings have a zip file.")
    paper.facts = facts(paper)
    if paper.kind in MEDIA_KINDS:
        try:
            check_media_archive(evaluations._case_files(paper.cases)[0], media, max_media_bytes)
        except InvalidChallengeData as exc:
            raise _refusal("Some files are missing or cannot be used.", exc) from None
        if paper.kind == "recordings":
            _measure(paper, media)
        return _check_texts(paper)
    choice = program(paper)
    if choice is None:
        if paper.kind in PROGRAM_ONLY:
            raise HTTPException(422, "Every question needs its correct answer.")
        if not paper.facts["short"]:
            raise HTTPException(422, "People cannot grade texts longer than 2,000 characters. Make them shorter, or add the correct answers so that a program can grade.")
        return
    inputs, references = evaluations._case_files(paper.cases)
    try:
        validate_challenge_data(inputs=inputs, ground_truth=references, scorer_name=choice[0],
                                scorer_params=json.dumps(choice[1]), media_archive=media,
                                max_media_archive_bytes=max_media_bytes)
    except InvalidChallengeData as exc:
        raise _refusal("Some questions cannot be graded.", exc) from None


def _measure(paper, media):
    """Keep how long each recording is, for the cost of drafts, and refuse
    those that no AI on OpenRouter would write out in one request."""
    known = media_files.lengths(media, [case["media"] for case in paper.cases])
    long = [f'"{name[:200]}" ({round(length)} seconds)' for name, length in known.items() if media_files.too_long(length)]
    if long:
        more = f" and {len(long) - 5} more" if len(long) > 5 else ""
        raise HTTPException(422, f"Cut these recordings into parts of at most {media_files.MAX_SECONDS} seconds: {', '.join(long[:5])}{more}.")
    paper.cases = [{**case, "seconds": known[case["media"]]} if known[case["media"]] else case for case in paper.cases]


def _refusal(message, exc):
    return HTTPException(422, {"message": message, "errors": [error.to_dict() for error in exc.errors]})


def _check_texts(paper):
    """The correct texts that exist, for practice too, must be ones the
    program can use. Those still missing are left out: it would refuse them."""
    cases = [{key: value for key, value in case.items() if key not in ("media", "seconds", "unclear")} for case in paper.cases if _answered(case)]
    if cases:
        check_texts(paper, cases)


def check_texts(paper, cases):
    inputs, references = evaluations._case_files(cases)
    try:
        validate_challenge_data(inputs=inputs, ground_truth=references, scorer_name=PROGRAM_ONLY[paper.kind],
                                scorer_params=json.dumps({"language": paper.output_language or "bo"}))
    except InvalidChallengeData as exc:
        raise _refusal("Some correct texts cannot be used.", exc) from None


def check_number(db, user):
    owned = db.query(func.count(Paper.id)).filter(Paper.owner_id == user.id, Paper.status == "active").scalar()
    if owned >= MAX_PAPERS:
        raise HTTPException(422, f"You have {MAX_PAPERS} papers. Delete one before you add another.")


def create(db, body, content, filename, media, user, now, storage_factory, max_media_bytes):
    check_number(db, user)
    task = _task(body)
    values = body.model_dump(exclude={"task"})
    paper = Paper(**values, task=task, owner_id=user.id, version=1, status="active", created_at=now, updated_at=now,
                  cases=parse(body.kind, task, content, filename))
    _check_files(paper, media, max_media_bytes)
    db.add(paper)
    terms.ensure(db, user, "task", task, now)
    db.flush()
    _store(db, paper, media, storage_factory)
    return paper


def replace_questions(db, paper, content, filename, media, now, storage_factory, max_media_bytes, note=""):
    from service import answer_judge, answer_key, choices, corrections, drafts, grades
    old_key = paper.media_key
    cases = parse(paper.kind, paper.task, content, filename)
    if media is None and cases == paper.cases:
        raise HTTPException(409, "These are the questions the paper has now.")
    _next_version(db, paper, cases, now)
    _check_files(paper, media, max_media_bytes)
    _keep_version(db, paper, note, now)
    answer_judge.clear(db, paper)
    choices.clear(db, paper)
    answer_key.clear(db, paper)
    grades.clear(db, paper)
    drafts.clear(db, paper)
    corrections.clear(db, paper)
    _store(db, paper, media, storage_factory)
    if old_key:
        _remove_file(storage_factory, old_key)
    return paper


def add_answers(db, paper, content, filename, now, note=""):
    """Add or correct the texts of page images or recordings, matched by file.

    An empty cell changes nothing, and examples that the table does not name
    stay as they are, so the texts can come in parts. The files are never
    touched here."""
    if paper.kind not in MEDIA_KINDS:
        raise HTTPException(422, "Only papers of page images or recordings get their correct texts this way.")
    rows = _rows(content, filename)
    if not rows:
        raise HTTPException(422, "The table has no rows.")
    named = [_media_row(row, number) for number, row in enumerate(rows, 1)]
    _refuse_copies([media for media, _, _ in named])
    known = {case["media"] for case in paper.cases}
    for number, (media, _, _) in enumerate(named, 1):
        if media not in known:
            raise HTTPException(422, f'Row {number}: this paper has no file "{media[:200]}".')
    changes = {media: (answer, chosen) for media, answer, chosen in named}
    cases = []
    for case in paper.cases:
        answer, chosen = changes.get(case["media"], (None, None))
        if answer is not None:
            case = {key: value for key, value in case.items() if key != "unclear"} | {"reference": answer}
        cases.append(_with_set(case, chosen) if chosen else case)
    if cases == paper.cases:
        raise HTTPException(409, "The table changes nothing: the paper has these texts now.")
    from service import corrections
    before = {case["media"]: case.get("reference") for case in paper.cases}
    corrections.replaced(db, paper, [case["media"] for case in cases if case.get("reference") != before[case["media"]]])
    set_texts(db, paper, cases, now, note)
    db.commit()
    return paper


def set_texts(db, paper, cases, now, note):
    """The same files with other texts, as the next version."""
    _next_version(db, paper, cases, now)
    paper.facts = facts(paper)
    _check_texts(paper)
    _keep_version(db, paper, note, now)


def set_answers(db, paper, cases, now, note):
    """The same questions with confirmed correct answers, as the next version."""
    _next_version(db, paper, cases, now)
    paper.facts = facts(paper)
    _keep_version(db, paper, note, now)


def _next_version(db, paper, cases, now):
    if db.query(PaperVersion.id).filter_by(paper_id=paper.id, version=paper.version).first() is None:
        # The first change: until now the paper itself was the only copy.
        _keep_version(db, paper, "", paper.created_at)
    paper.cases = cases
    paper.version += 1
    paper.updated_at = now


def _keep_version(db, paper, note, at):
    db.add(PaperVersion(paper_id=paper.id, version=paper.version, cases=paper.cases, facts=paper.facts, note=note, created_at=at))


def versions(db, paper):
    """Every version of a paper whose questions were replaced, newest first."""
    rows = (db.query(PaperVersion).options(defer(PaperVersion.cases)).filter_by(paper_id=paper.id)
            .order_by(PaperVersion.version.desc()))
    return [{"version": row.version, "question_count": row.facts.get("count", 0), "has_key": bool(row.facts.get("has_key")),
             **_counts(row.facts), "note": row.note, "created_at": row.created_at} for row in rows]


def read_version(db, paper, number):
    """The questions and correct answers of one version, for the owner."""
    row = db.query(PaperVersion).filter_by(paper_id=paper.id, version=number).first()
    if row is None:
        raise HTTPException(404, "This paper has no such version.")
    return {"version": row.version, "questions": _questions(row.cases, True)}


def _store(db, paper, media, storage_factory):
    """Commit the paper together with its zip file, or neither."""
    key = None
    try:
        if media is not None:
            key = private_key("platform", "papers", str(paper.id), f"media-v{paper.version}.zip")
            media.seek(0)
            storage_factory().put(key, media, "application/zip")
        paper.media_key = key
        db.commit()
    except Exception:
        db.rollback()
        if key:
            storage_factory().delete(key)
        raise


def patch(db, paper, body, now):
    changes = body.model_dump(exclude_unset=True)
    if any(changes.get(name, "") is None for name in ("name", "description", "access", "rights_confirmed", "writing_rules")):
        raise HTTPException(422, "Required fields cannot be null.")
    for name, value in changes.items():
        setattr(paper, name, value)
    if paper.access == "public" and not (paper.maker and paper.license and paper.rights_confirmed):
        db.rollback()
        raise HTTPException(422, "To share a paper with everyone, say who made it, choose a license and confirm that you may share it.")
    paper.updated_at = now
    db.commit()
    return paper


def delete(db, paper, now, storage_factory):
    """Remove the questions, the correct answers, the older versions and the files. The empty row
    stays, because tests made with the paper name it."""
    key = paper.media_key
    from service import answer_judge, answer_key, choices, corrections, drafts, grades
    answer_judge.clear(db, paper)
    choices.clear(db, paper)
    answer_key.clear(db, paper)
    grades.clear(db, paper)
    drafts.clear(db, paper)
    corrections.clear(db, paper, checkers=True)
    db.query(PaperVersion).filter_by(paper_id=paper.id).delete(synchronize_session=False)
    paper.status, paper.access, paper.cases, paper.facts, paper.media_key, paper.updated_at = "deleted", "private", [], {}, None, now
    db.commit()
    if key:
        _remove_file(storage_factory, key)


def _remove_file(storage_factory, key):
    """The change is saved already, so a storage problem must not look like a
    failed save; the operator finds the file in the log."""
    for attempt in range(3):
        try:
            return storage_factory().delete(key)
        except Exception:  # noqa: BLE001
            logger.exception("Attempt %s to delete the paper file %s failed", attempt + 1, key)


def _questions(cases, with_answers):
    return [{"id": case["id"], "input": case["input"], **({"answer": case.get("reference")} if with_answers else {}),
             **({"file": case["media"], "set": case.get("set", TEST)} if case.get("media") else {}),
             **({"unclear": True} if case.get("unclear") else {})}
            for case in cases]


def read(db, paper, user, *, detail=False):
    owner = manages(paper, user)
    maker = db.get(User, paper.owner_id)
    result = {name: getattr(paper, name) for name in (
        "name", "description", "kind", "task", "input_language", "output_language", "access", "maker",
        "license", "version", "created_at", "updated_at")}
    result.update(id=str(paper.id), question_count=paper.facts.get("count", 0), has_key=bool(paper.facts.get("has_key")),
                  **_counts(paper.facts), owned=user is not None and paper.owner_id == user.id, can_manage=owner,
                  publisher=maker.username if maker else None, grading=grading(paper, user))
    if detail:
        if owner:
            result["writing_rules"] = paper.writing_rules
            result["made_from"] = str(paper.made_from) if paper.made_from else None
        result["questions"] = _questions(paper.cases, owner)
        # Questions that were taken out of a shared paper stay with its owner.
        result["versions"] = versions(db, paper) if owner else []
        tests = db.query(Evaluation).filter(Evaluation.paper_id == paper.id).order_by(Evaluation.created_at.desc()).limit(200)
        result["tests"] = [
            {"id": str(test.id), "name": test.name, "status": test.status, "methods": test.methods,
             "paper_version": test.paper_version, "can_participate": access.participates(db, test, user)}
            for test in tests if access.visible(db, test, user)]
    return result


def listing(db, user):
    """Your papers first, then those shared with everyone; newest first."""
    active = (db.query(Paper).options(defer(Paper.cases)).filter(Paper.status == "active")
              .order_by(Paper.updated_at.desc(), Paper.id))
    owner = user.id if user else None
    mine = active.filter(Paper.owner_id == owner).all() if user else []
    shared = active.filter(Paper.access == "public", Paper.owner_id != (owner or "")).limit(500).all()
    return {"items": [read(db, paper, user) for paper in [*mine, *shared]]}


def check_methods(paper, methods, scorer, user):
    """Refuse a way of grading that the kind of answer does not allow, and
    return the program and its settings for a test graded by a program."""
    allowed = grading(paper, user)
    if "script" in methods:
        if scorer and scorer["name"] == GEMBA and allowed["gemba"]:
            # The judge reads these names; without them it would be told that
            # every translation goes from Tibetan to English.
            languages = {item["code"]: item["label"] for item in LANGUAGES}
            return GEMBA, {**scorer["params"],
                           "source_language": languages.get(paper.input_language, paper.input_language),
                           "target_language": languages.get(paper.output_language, paper.output_language)}
        if not allowed["program"]:
            raise HTTPException(422, "Only its maker can start a test with this paper." if program(paper) and not manages(paper, user)
                                else "A program can grade this paper only when it has the correct answers.")
        return program(paper)
    if any(not allowed[method] for method in methods):
        raise HTTPException(422, "Only its maker can start a test with this paper." if not manages(paper, user) and paper.kind in PROGRAM_ONLY
                            else "People and an AI judge cannot grade this paper. A program does, with the correct answers.")
    return None


def _category(db, task, user):
    """The category an old-style benchmark needs. The most used one of the
    same kind of work, else one with a matching name, else a new one: no page
    can add a category."""
    found = (db.query(Challenge.category_id).join(Evaluation, Evaluation.benchmark_id == Challenge.id)
             .filter(Evaluation.task == task).group_by(Challenge.category_id)
             .order_by(func.count().desc(), Challenge.category_id).first())
    if found:
        return found[0]
    names = CATEGORIES.get(task, CATEGORIES["other"])
    row = (db.query(Category).filter(func.lower(func.trim(Category.name)).in_([name.lower() for name in names]))
           .order_by(Category.name, Category.id).first())
    if not row:
        row = Category(name=names[0], created_by=user.id, updated_by=user.id)
        db.add(row)
        db.flush()  # saved together with the test, or not at all
    return row.id


def create_test(db, body, user, now, storage_factory, max_media_bytes):
    """A draft test with this paper's questions, kind of work and languages."""
    # Locked, so its questions and files cannot be replaced or deleted halfway.
    paper = lookup(db, body.paper_id, user, lock=True)
    chosen = check_methods(paper, body.methods, body.scorer.model_dump() if body.scorer else None, user)
    if body.reference_mode == "reference" and not grading(paper, user)["key_for_judge"]:
        raise HTTPException(422, "Only the paper's owner can show the correct answers to the AI judge, and every question needs one.")
    owner = manages(paper, user)
    hidden = ("seconds",) if owner else ("seconds", "reference", "metadata")
    cases = [{key: value for key, value in (with_guide(case) if owner and not chosen else case).items() if key not in (*hidden, *KEY_DETAILS)}
             for case in test_cases(paper.cases)]
    body = body.model_copy(update=dict(task=paper.task, input_language=paper.input_language,
                                       output_language=paper.output_language))
    test = evaluations.create(db, body, user, now, commit=False)
    test.paper_version = paper.version
    if chosen:
        storage = storage_factory()
        archive = io.BytesIO(storage.get(paper.media_key)) if paper.media_key else None
        if archive and len(cases) < len(paper.cases):
            archive = _only_files(archive, {case["media"] for case in cases})
        inputs, references = evaluations._case_files(cases)
        try:
            return evaluations.configure_benchmark(
                db, test, user, now, storage, category_id=_category(db, paper.task, user), scorer_name=chosen[0],
                scorer_params=json.dumps(chosen[1]), inputs=inputs, ground_truth=references, media_archive=archive,
                max_media_bytes=max_media_bytes, case_snapshot=cases)
        finally:
            if archive:
                archive.close()
    test.dataset_version = 1
    db.add(DatasetVersion(evaluation_id=test.id, version=1, cases=cases, created_by=user.id, created_at=now))
    db.commit()
    return test


def _only_files(archive, names):
    """A zip with only these files, on disk because it can be large: people
    who take part in a test must not get the practice examples."""
    kept = tempfile.TemporaryFile()
    try:
        with archive, zipfile.ZipFile(archive) as source, zipfile.ZipFile(kept, "w") as target:
            for name in sorted(names):
                info = source.getinfo(name)
                with source.open(info) as file, target.open(copy.copy(info), "w") as out:
                    shutil.copyfileobj(file, out)
    except BaseException:
        kept.close()
        raise
    kept.seek(0)
    return kept


def named(db, evaluation, user):
    """The paper of a test for a viewer who may open it, or None."""
    if not evaluation.paper_id:
        return None
    paper = db.get(Paper, evaluation.paper_id)
    if paper is None or not readable(paper, user):
        return None
    return {"id": str(paper.id), "name": paper.name, "version": evaluation.paper_version}
