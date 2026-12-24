"""Experts grade the answers that AIs gave to a paper's questions.

(Design: arena_frontend docs/designs/2026-12-24-grade-each-answer.md.)

The AIs answer every question once (``service.drafts``). The owner and the
experts they invite see one question with all its answers, without the names
of the AIs. For each answer they give a score and a verdict, and write notes
on the words that are wrong. Nobody sees the grades of another person while
grading; the owner reads all of them in ``notes``. An expert never gets the
correct answers of the paper.
"""
from fastapi import HTTPException

from models import User
from models.platform import AnswerGrade, Draft, Paper, PaperChecker
from service import corrections, drafts, papers

OWNER, EXPERT = "owner", "expert"
VERDICTS = ("correct", "partly", "wrong")
CHANGED = "These grades were changed on another page. Load them again."
RANKED_FROM = 10
"""Graded questions before the names of the AIs appear, or all if fewer."""


def lookup(db, identifier, user, *, lock=False):
    """The paper and what ``user`` is for it: its owner or an invited expert."""
    paper = db.get(Paper, identifier, with_for_update=True if lock else None)
    role = None
    if paper is not None and paper.status == "active" and paper.kind in papers.ANSWER_KINDS:
        role = OWNER if papers.manages(paper, user) else EXPERT if db.get(PaperChecker, (paper.id, user.id)) else None
    if role is None:
        raise HTTPException(404, "This paper does not exist or is private.")
    return paper, role


def answers(db, paper):
    """The finished answers by question, each with its letter."""
    found = {}
    for row in drafts.in_order(db.query(Draft).filter_by(paper_id=paper.id)):
        found.setdefault(row.media, []).append(row)
    return {question: [(drafts.letter(place), row) for place, row in enumerate(rows) if row.status == "done"]
            for question, rows in found.items()}


def complete_grades(db, paper):
    """The grades that count, by answer."""
    found = {}
    for grade in db.query(AnswerGrade).filter_by(paper_id=paper.id).order_by(AnswerGrade.updated_at, AnswerGrade.id):
        if grade.complete:
            found.setdefault(grade.draft_id, []).append(grade)
    return found


def _state(rows, graded):
    """How far one person is with one question; ``graded`` are their answers."""
    done = sum(row.id in graded for _, row in rows)
    return "done" if rows and done == len(rows) else "started" if done else "open"


def read(db, paper, user, role):
    found, everybody = answers(db, paper), complete_grades(db, paper)
    mine = {draft for draft, rows in everybody.items() if any(row.user_id == user.id for row in rows)}
    questions = []
    for case in paper.cases:
        rows = found.get(case["id"], [])
        entry = {"id": case["id"], "input": case["input"], "answers": len(rows), "status": _state(rows, mine)}
        if role == OWNER:
            people = {grade.user_id for _, row in rows for grade in everybody.get(row.id, [])}
            entry["graded_by"] = sum(_state(rows, {draft for draft, given in everybody.items() if any(g.user_id == person for g in given)}) == "done" for person in people)
            entry["differ"] = any(len({grade.verdict for grade in everybody.get(row.id, [])}) > 1 for _, row in rows)
        questions.append(entry)
    result = {"role": role, "name": paper.name, "kind": paper.kind, "language": paper.output_language, "questions": questions}
    if role == OWNER:
        result["experts"] = [{"user_id": person.id, "username": person.username} for person in
                             db.query(User).join(PaperChecker, PaperChecker.user_id == User.id)
                             .filter(PaperChecker.paper_id == paper.id).order_by(User.username)]
    return result


def _case(paper, identifier):
    case = next((case for case in paper.cases if case["id"] == identifier), None)
    if case is None:
        raise HTTPException(404, "This paper has no such question.")
    return case


def item(db, paper, user, question):
    case = _case(paper, question)
    rows = answers(db, paper).get(question, [])
    mine = {grade.draft_id: grade for grade in db.query(AnswerGrade).filter_by(paper_id=paper.id, user_id=user.id)}
    return {"id": question, "input": case["input"], "answers": [
        {"id": str(row.id), "label": label, "text": row.output, "grade": _own(mine.get(row.id))} for label, row in rows]}


def _own(grade):
    return grade and {"score": grade.score, "verdict": grade.verdict, "note": grade.note, "marks": grade.marks, "revision": grade.revision}


def _marks(text, marks):
    """The marks with the words they are about, in the order of the text."""
    result = []
    for mark in sorted(marks, key=lambda mark: (mark.start, mark.end)):
        quote = text[mark.start:mark.end]
        if not mark.start < mark.end <= len(text) or not quote.strip():
            raise HTTPException(422, "The selected words are not in this answer. Select them again.")
        if not mark.note.strip():
            raise HTTPException(422, "Write what is wrong with the selected words.")
        result.append({"start": mark.start, "end": mark.end, "quote": quote, "note": mark.note.strip()})
    return result


def save(db, paper, body, user, now):
    """Keep one person's grades of one question, all of them or none.
    ``paper`` is locked."""
    _case(paper, body.question)
    rows = {row.id: row for _, row in answers(db, paper).get(body.question, [])}
    if len({change.answer for change in body.grades}) != len(body.grades):
        raise HTTPException(422, "Grade each answer once.")
    kept = {grade.draft_id: grade for grade in db.query(AnswerGrade).filter_by(paper_id=paper.id, user_id=user.id)}
    for change in body.grades:
        row, grade = rows.get(change.answer), kept.get(change.answer)
        if row is None:
            raise HTTPException(409, "One of these answers is not there any more. Load the page again.")
        if (grade.revision if grade else 0) != change.revision:
            raise HTTPException(409, CHANGED)
        values = dict(score=change.score, verdict=change.verdict, note=change.note.strip(), marks=_marks(row.output, change.marks))
        if grade is None:
            grade = AnswerGrade(paper_id=paper.id, draft_id=row.id, user_id=user.id, revision=0)
            db.add(grade)
        elif all(getattr(grade, name) == value for name, value in values.items()):
            continue
        for name, value in values.items():
            setattr(grade, name, value)
        grade.revision += 1
        grade.updated_at = now
    db.commit()


def notes(db, paper):
    """Every grade that counts, with the words its notes are about."""
    found, everybody = answers(db, paper), complete_grades(db, paper)
    names = _people(db, everybody)
    return [{"question": case["id"], "input": case["input"], "answer": label, "text": row.output, "person": names.get(grade.user_id),
             "score": grade.score, "verdict": grade.verdict, "note": grade.note, "marks": grade.marks}
            for case in paper.cases for label, row in found.get(case["id"], []) for grade in everybody.get(row.id, [])]


def _people(db, everybody):
    identifiers = {grade.user_id for given in everybody.values() for grade in given}
    return {person.id: person.username for person in db.query(User).filter(User.id.in_(identifiers))}


def results(db, paper):
    """The AIs by the average score that people gave, on the questions where
    every compared answer has a grade."""
    found, everybody = answers(db, paper), complete_grades(db, paper)
    scored = {}
    for question, rows in found.items():
        for _, row in rows:
            if given := everybody.get(row.id):
                scored.setdefault(row.writer, {})[question] = given
    finished = sum(bool(rows) and all(row.id in everybody for _, row in rows) for rows in found.values())
    result = {"left": max(0, min(RANKED_FROM, len(paper.cases)) - finished), "questions": 0, "ais": [], "not_compared": [], "graded_by": "people"}
    if result["left"] or not scored:
        return result
    result.update(compare(scored, corrections._names(db, paper)))
    return result


def compare(scored, names):
    """``scored`` is ``{writer: {question: grades}}``, a grade being anything
    with a score and a verdict."""
    most = max(map(len, scored.values()))
    compared = {writer: given for writer, given in scored.items() if 2 * len(given) >= most}
    common = sorted(set.intersection(*(set(given) for given in compared.values())))
    if not common:
        return {"not_compared": sorted(names(writer) for writer in scored)}
    ranked = []
    for writer, given in compared.items():
        # Each question counts once, also when two people graded it.
        scores = [sum(grade.score for grade in given[question]) / len(given[question]) for question in common]
        verdicts = {verdict: sum(sum(grade.verdict == verdict for grade in given[question]) / len(given[question]) for question in common) / len(common)
                    for verdict in VERDICTS}
        ranked.append((sum(scores) / len(scores), names(writer), scores, verdicts))
    ranked.sort(key=lambda entry: (-entry[0], entry[1]))
    lost = [[100 - score for score in scores] for _, _, scores, _ in ranked]
    return {"questions": len(common), "not_compared": sorted(names(writer) for writer in scored if writer not in compared),
            "ais": [{"name": name, "score": round(score, 1), "verdicts": verdicts,
                     "equal_to_first": place > 0 and corrections._can_be_chance(lost[0], lost[place])}
                    for place, (score, name, _, verdicts) in enumerate(ranked)]}


def clear(db, paper):
    """Before the answers go: their grades are about them."""
    db.query(AnswerGrade).filter_by(paper_id=paper.id).delete(synchronize_session=False)
