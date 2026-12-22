"""The questions of exam papers, kept once and used in any evaluation.

The list of papers (titles, colleges, lineages) lives in the knowledge base;
here a paper is only its ID, for example ``BB-089``. Questions are private:
only administrators read or change them here. An evaluation made from them
records the papers and versions in ``Evaluation.exam_papers`` and stays with
its team (see ``require_team``).
"""
import re

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from models.platform import DatasetVersion, ExamPaperVersion

PAPER_ID = r"^[A-Z]{2,4}-\d{3,5}$"
MAX_PAPERS = 200
MAX_QUESTIONS = 1000


def _latest(db, paper_ids=None):
    newest = db.query(ExamPaperVersion.paper_id, func.max(ExamPaperVersion.version).label("version"))
    if paper_ids is not None:
        newest = newest.filter(ExamPaperVersion.paper_id.in_(paper_ids))
    newest = newest.group_by(ExamPaperVersion.paper_id).subquery()
    return db.query(ExamPaperVersion).join(
        newest, (ExamPaperVersion.paper_id == newest.c.paper_id) & (ExamPaperVersion.version == newest.c.version))


def summaries(db):
    """The papers that have questions now. One whose questions were all removed is left out."""
    rows = _latest(db).order_by(ExamPaperVersion.paper_id)
    return [dict(paper_id=row.paper_id, version=row.version, question_count=len(row.questions),
                 checked=row.checked, updated_at=row.created_at) for row in rows if row.questions]


def _read(paper_id, row):
    if row is None:
        return dict(paper_id=paper_id, version=0, questions=[], checked=False, updated_at=None)
    return dict(paper_id=paper_id, version=row.version, questions=row.questions, checked=row.checked,
                updated_at=row.created_at)


def read(db, paper_id):
    return _read(paper_id, _latest(db, [paper_id]).first())


def save(db, paper_id, body, user, now):
    """Keep the questions as a new version. The caller names the version it started from."""
    current = _latest(db, [paper_id]).first()
    if (current.version if current else 0) != body.base_version:
        raise _changed()
    row = ExamPaperVersion(paper_id=paper_id, version=body.base_version + 1, checked=body.checked,
                           questions=[question.model_dump(exclude_none=True) for question in body.questions],
                           created_by=user.id, created_at=now)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        # Someone else saved the same version number at the same moment.
        db.rollback()
        raise _changed() from None
    return _read(paper_id, row)


def _changed():
    return HTTPException(409, "Someone else saved this paper in the meantime. Open it again to see their version.")


def parse_ids(value):
    ids = list(dict.fromkeys(part.strip() for part in (value or "").split(",") if part.strip()))
    if not ids or len(ids) > MAX_PAPERS or any(not re.match(PAPER_ID, paper_id) for paper_id in ids):
        raise HTTPException(422, f"Name 1 to {MAX_PAPERS} exam papers by their IDs, for example BB-089,BB-090.")
    return ids


def _parse_versions(value):
    """``BB-089:2,BB-090:1`` as {id: version}."""
    versions = {}
    for part in value.split(","):
        paper_id, _, version = part.strip().partition(":")
        if not re.match(r"^\d{1,6}$", version):
            raise HTTPException(422, "Name each exam paper with its version, for example BB-089:2.")
        versions[paper_id] = int(version)
    parse_ids(",".join(versions))
    return versions


def create_evaluation(db, body, value, user, now):
    """A draft with the papers' questions as its first dataset."""
    from service import platform_evaluations as evaluations

    seen = _parse_versions(value)
    if body.task != "question_answer" or body.methods == ["script"] or body.reference_mode == "reference":
        raise HTTPException(422, "Exam papers have no correct answers yet. Use them for questions graded by people, or by an AI in blind comparison.")
    rows, used, _repeated = cases(db, list(seen))
    if any(paper["version"] != seen[paper["id"]] for paper in used):
        raise HTTPException(409, "An exam paper has changed since you chose it. Choose the papers again to see its new questions.")
    evaluation = evaluations.create(db, body, user, now, commit=False)
    evaluation.exam_papers = [{"id": paper["id"], "version": paper["version"]} for paper in used]
    require_team(evaluation)
    evaluation.dataset_version = 1
    db.add(DatasetVersion(evaluation_id=evaluation.id, version=1, cases=rows, created_by=user.id, created_at=now))
    db.commit()
    return evaluation


def cases(db, paper_ids):
    """The papers' questions as evaluation cases, in the order asked for.

    A question in more than one paper is used once and keeps every paper it
    comes from. Returns the cases, the papers with their versions, and how
    many repeated questions were left out.
    """
    found = {row.paper_id: row for row in _latest(db, paper_ids) if row.questions}
    missing = [paper_id for paper_id in paper_ids if paper_id not in found]
    if missing:
        raise HTTPException(422, f"These exam papers have no questions yet: {', '.join(missing)}.")
    by_text, repeated = {}, 0
    for paper_id in paper_ids:
        row = found[paper_id]
        for number, question in enumerate(row.questions, 1):
            origin = {"id": paper_id, "version": row.version, "question": number}
            if question["text"] in by_text:
                by_text[question["text"]]["metadata"]["exam_papers"].append(origin)
                repeated += 1
                continue
            case = {"id": f"{paper_id}-v{row.version}-q{number:02d}", "input": question["text"],
                    "metadata": {"exam_papers": [origin]}}
            if question.get("section"):
                case["details"] = {"topic": question["section"]}
            by_text[question["text"]] = case
    if len(by_text) > MAX_QUESTIONS:
        raise HTTPException(422, "Choose fewer papers: an evaluation starts with at most 1,000 questions.")
    papers = [{"id": paper_id, "version": found[paper_id].version, "checked": found[paper_id].checked} for paper_id in paper_ids]
    return list(by_text.values()), papers, repeated


def require_team(evaluation):
    """Exam questions are never open to everyone, whatever the grading method."""
    if evaluation.exam_papers and evaluation.participant_access != "team":
        raise HTTPException(422, "An evaluation with exam papers is for its team and assigned reviewers only.")
