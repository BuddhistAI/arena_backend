"""People correct the AIs' drafts of a paper's recordings or page images.

(Design: arena_frontend docs/designs/2026-12-24-correct-the-drafts.md.)

The owner corrects. A checker, invited by the owner, sees the files and the
finished texts of others, but no drafts. No text becomes a correct text before
the owner puts it into the paper (``publish``). While a person corrects, no
response says which AI wrote a draft; only the ranking (``results``) has names.
"""
import hashlib
import random
import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher

from fastapi import HTTPException

from models import User
from models.platform import Draft, DraftRun, Paper, PaperChecker, PaperText
from service import drafts, papers, scorer_catalogue
from service.platform_evaluations import find_user

OWNER, CHECKER = "owner", "checker"
FINISHED = ("done", "unclear")
CHANGED = "This text was changed on another page. Load it again."

RANKED_WITHOUT_PRACTICE = 10
"""Finished files before a ranking, when none is for practice."""
FEWEST_FILES = 5
"""With fewer files every AI counts as equal to the first."""
RESAMPLES = 1000
MISTAKES, MISTAKE_WORDS = 3, 3


def lookup(db, identifier, user, *, lock=False):
    """The paper and what ``user`` is for it: its owner or a checker."""
    paper = db.get(Paper, identifier, with_for_update=True if lock else None)
    role = None
    if paper is not None and paper.status == "active" and paper.kind in papers.MEDIA_KINDS:
        role = OWNER if papers.manages(paper, user) else CHECKER if db.get(PaperChecker, (paper.id, user.id)) else None
    if role is None:
        raise HTTPException(404, "This paper does not exist or is private.")
    return paper, role


def _case(paper, name):
    for place, case in enumerate(paper.cases):
        if case["media"] == name:
            return place, case
    raise HTTPException(404, "This paper has no such file.")


def _status(case, row):
    if row:
        return row.status
    return "unclear" if case.get("unclear") else "done" if papers._answered(case) else "open"


def _rows(db, paper):
    return {row.media: row for row in db.query(PaperText).filter_by(paper_id=paper.id)}


def _for_checker(row, user):
    return row is not None and row.status in FINISHED and row.corrected_by != user.id


def read(db, paper, user, role):
    """Every file with its state, practice first, without the texts."""
    rows = _rows(db, paper)
    cases = sorted(paper.cases, key=lambda case: case.get("set") != papers.PRACTICE)
    if role == CHECKER:
        cases = [case for case in cases if _for_checker(rows.get(case["media"]), user)]
    files = [{"file": case["media"], "set": case.get("set", papers.TEST), "status": _status(case, row),
              "check": row.check_status if row else None, "saved": _status(case, row) in FINISHED and (row is None or row.paper_version is not None)}
             for case in cases for row in [rows.get(case["media"])]]
    result = {"role": role, "name": paper.name, "kind": paper.kind, "language": paper.input_language, "rules": paper.writing_rules, "files": files}
    if role == OWNER:
        result["to_publish"] = len(_publishable(rows.values()))
        result["checkers"] = [{"user_id": person.id, "username": person.username} for person in
                              db.query(User).join(PaperChecker, PaperChecker.user_id == User.id)
                              .filter(PaperChecker.paper_id == paper.id).order_by(User.username)]
    return result


def _turn(paper, place, rows):
    """The draft to begin a file with: the AIs take turns, in an order that
    has nothing to do with their names."""
    rows = sorted(rows, key=lambda row: hashlib.sha256(f"{paper.id} {row.writer}".encode()).hexdigest())
    return rows[place % len(rows)] if rows else None


def _letters(db, paper, name):
    """The finished drafts of one file by letter, as on the paper's page."""
    rows = drafts.in_order(db.query(Draft).filter_by(paper_id=paper.id, media=name))
    return {drafts.letter(place): row for place, row in enumerate(rows) if row.status == "done"}


def item(db, paper, user, role, name):
    """One file with its text. A file that nobody has begun comes with a draft."""
    place, case = _case(paper, name)
    row = db.query(PaperText).filter_by(paper_id=paper.id, media=name).first()
    result = {"file": name, "set": case.get("set", papers.TEST), "status": _status(case, row),
              "text": row.text if row else case.get("reference") or "", "revision": row.revision if row else 0,
              "draft": None, "drafts": [], "check": None}
    if role == CHECKER:
        if not _for_checker(row, user):
            raise HTTPException(404, "This text is not ready to check.")
        if row.checked_by == user.id:
            result["check"] = {"status": row.check_status, "text": row.check_text}
        return result
    found = _letters(db, paper, name)
    result["drafts"] = [{"label": label, "text": draft.output} for label, draft in found.items()]
    writer = row.writer if row else None
    if result["status"] == "open" and (first := _turn(paper, place, list(found.values()))):
        writer, result["text"] = first.writer, first.output
    result["draft"] = next((label for label, draft in found.items() if draft.writer == writer), None)
    if row and row.check_status:
        checker = db.get(User, row.checked_by)
        result["check"] = {"status": row.check_status, "text": row.check_text, "by": checker.username if checker else None}
    return result


def _usable(paper, body):
    text = body.text.strip() if body.status == "done" else body.text
    if body.status == "done":
        if not text:
            raise HTTPException(422, "Write the text first, or choose “Cannot be understood”.")
        # Found now and not only when all the texts go into the paper.
        papers.check_texts(paper, [{"id": "1", "input": body.file, "reference": text}])
    return text


def save(db, paper, body, user, now):
    """Keep one text, finished or not. ``paper`` is locked."""
    _case(paper, body.file)
    row = db.query(PaperText).filter_by(paper_id=paper.id, media=body.file).first()
    if (row.revision if row else 0) != body.revision:
        raise HTTPException(409, CHANGED)
    text = _usable(paper, body)
    draft = None
    if body.draft is not None:
        draft = _letters(db, paper, body.file).get(body.draft)
        if draft is None:
            raise HTTPException(409, "This draft is not there any more. Load the page again.")
    if row is None:
        row = PaperText(paper_id=paper.id, media=body.file, revision=0)
        db.add(row)
    elif (row.text, row.status) == (text, body.status) and row.check_status != "differs":
        return row
    if row.check_status == "differs":
        # Both texts were in sight: finishing it settles the difference.
        if body.status in FINISHED:
            row.check_status = "settled"
    elif (row.text, row.status) != (text, body.status):
        row.check_status = row.check_text = row.checked_by = row.checked_at = None
    row.text, row.status, row.corrected_by, row.updated_at, row.paper_version = text, body.status, user.id, now, None
    row.revision += 1
    if draft is None:
        row.writer = row.draft = None
    elif row.writer != draft.writer:
        row.writer, row.draft = draft.writer, draft.output
    db.commit()
    return row


def _same(one, other):
    """Spaces and line breaks are no difference between two people."""
    return "".join(unicodedata.normalize("NFC", one).split()) == "".join(unicodedata.normalize("NFC", other).split())


def check(db, paper, body, user, now):
    """What a second person makes of a finished text. ``paper`` is locked."""
    row = db.query(PaperText).filter_by(paper_id=paper.id, media=body.file).first()
    if not _for_checker(row, user):
        raise HTTPException(404, "This text is not ready to check.")
    if row.revision != body.revision:
        raise HTTPException(409, CHANGED)
    if row.check_status == "settled" or (row.checked_by and row.checked_by != user.id):
        raise HTTPException(409, "Somebody has checked this text already.")
    text = _usable(paper, body)
    agreed = body.status == row.status and (row.status == "unclear" or _same(text, row.text))
    row.check_status = "agreed" if agreed else "differs"
    row.check_text = text if body.status == "done" else None
    row.checked_by, row.checked_at = user.id, now
    row.revision += 1
    db.commit()


def _publishable(rows):
    return [row for row in rows if row.status in FINISHED and row.paper_version is None and row.check_status != "differs"]


def publish(db, paper, now):
    """The finished texts become the paper's correct texts, as its next
    version. Texts on which two people differ wait. ``paper`` is locked."""
    ready = {row.media: row for row in _publishable(_rows(db, paper).values())}
    if not ready:
        raise HTTPException(409, "There are no new finished texts.")
    cases = []
    for case in paper.cases:
        if row := ready.get(case["media"]):
            case = {key: value for key, value in case.items() if key not in ("reference", "unclear")}
            case.update({"unclear": True} if row.status == "unclear" else {"reference": row.text})
        cases.append(case)
    if cases != paper.cases:
        papers.set_texts(db, paper, cases, now, "")
    for row in ready.values():
        row.paper_version = paper.version
    db.commit()


def replaced(db, paper, names):
    """A table brought other texts for these files, so the finished ones made
    here are out of date. Those still being written stay."""
    db.query(PaperText).filter(PaperText.paper_id == paper.id, PaperText.media.in_(names),
                               PaperText.status != "started").delete(synchronize_session=False)


def clear(db, paper, *, checkers=False):
    db.query(PaperText).filter_by(paper_id=paper.id).delete(synchronize_session=False)
    if checkers:
        db.query(PaperChecker).filter_by(paper_id=paper.id).delete(synchronize_session=False)


def add_checker(db, paper, body, actor, now):
    """Let another person check the texts, or grade the answers."""
    grades = paper.kind in papers.ANSWER_KINDS
    person = find_user(db, body)
    if person.id == paper.owner_id:
        raise HTTPException(422, "The owner can grade already." if grades else "Choose another person: nobody checks their own texts.")
    if db.get(PaperChecker, (paper.id, person.id)):
        raise HTTPException(409, "This person can grade already." if grades else "This person can check already.")
    db.add(PaperChecker(paper_id=paper.id, user_id=person.id, added_by=actor.id, created_at=now))
    db.commit()


def remove_checker(db, paper, user_id):
    if not db.query(PaperChecker).filter_by(paper_id=paper.id, user_id=user_id).delete(synchronize_session=False):
        raise HTTPException(404, "This person was not invited here.")
    db.commit()


def results(db, paper):
    """The early ranking: every AI's character errors against the finished
    texts, on the files that all compared AIs wrote."""
    rows = _rows(db, paper)
    states = {case["media"]: _status(case, rows.get(case["media"])) for case in paper.cases}
    practice = [case["media"] for case in paper.cases if case.get("set") == papers.PRACTICE]
    finished = sum(state in FINISHED for state in states.values())
    wanted = len(practice) or min(RANKED_WITHOUT_PRACTICE, len(states))
    so_far = sum(states[name] in FINISHED for name in practice) if practice else finished
    result = {"left": max(0, wanted - so_far), "files": 0, "ais": [], "not_compared": []}
    if result["left"]:
        return result
    texts = {case["media"]: rows[case["media"]].text if case["media"] in rows else case["reference"]
             for case in paper.cases if states[case["media"]] == "done"}
    written = {}
    for draft in db.query(Draft).filter_by(paper_id=paper.id, status="done"):
        if draft.media in texts:
            written.setdefault(draft.writer, {})[draft.media] = draft.output
    if not written:
        return result
    most = max(map(len, written.values()))
    compared = {writer: outputs for writer, outputs in written.items() if 2 * len(outputs) >= most}
    common = [name for name in texts if all(name in outputs for outputs in compared.values())]
    names = _names(db, paper)
    if not common:
        result["not_compared"] = sorted(names(writer) for writer in written)
        return result
    language = paper.output_language or "bo"
    ranked = []
    for writer, outputs in compared.items():
        score = scorer_catalogue.score("cer", {name: name for name in common}, {name: texts[name] for name in common},
                                       {name: outputs[name] for name in common}, {"language": language})
        ranked.append((score.headline_metric, names(writer), [score.details["items"][name]["rate"] for name in common],
                       _mistakes([(outputs[name], texts[name]) for name in common], language)))
    ranked.sort(key=lambda entry: entry[:2])
    result.update(files=len(common), not_compared=sorted(names(writer) for writer in written if writer not in compared),
                  ais=[{"name": name, "errors": rate, "equal_to_first": place > 0 and _can_be_chance(ranked[0][2], rates), "mistakes": mistakes}
                       for place, (rate, name, rates, mistakes) in enumerate(ranked)])
    return result


def _names(db, paper):
    known = {writer: model["name"] for run in db.query(DraftRun).filter_by(paper_id=paper.id)
             for writer, model in run.models.items() if model.get("name")}
    return lambda writer: writer.removeprefix(drafts.FILE) if writer.startswith(drafts.FILE) else known.get(writer, writer)


def _can_be_chance(first, other):
    """Whether the files, drawn again by lot, would often enough show no
    difference (a paired bootstrap, 95%)."""
    gaps = [b - a for a, b in zip(first, other)]
    if len(gaps) < FEWEST_FILES:
        return True
    draw = random.Random(0)
    sums = sorted(sum(draw.choices(gaps, k=len(gaps))) for _ in range(RESAMPLES))
    return sums[int(RESAMPLES * 0.025)] <= 0


def _words(text, language):
    text = unicodedata.normalize("NFC", text)
    if language.split("-")[0] == "bo":
        return re.findall(r"[^\s\u0f0b\u0f0c\u0f0d-\u0f14]+", text)
    if language.split("-")[0] in ("zh", "ja", "lzh"):
        return [letter for letter in text if letter.isalnum()]
    return re.findall(r"[^\W_]+(?:['’][^\W_]+)*", text)


def _mistakes(pairs, language):
    """The words this AI wrote wrongly in the same way at least twice."""
    found = Counter()
    joint = {"bo": "\u0f0b", "zh": "", "ja": "", "lzh": ""}.get(language.split("-")[0], " ")
    for wrong, right in pairs:
        wrong, right = _words(wrong, language), _words(right, language)
        for kind, a, b, c, d in SequenceMatcher(None, wrong, right, autojunk=False).get_opcodes():
            if kind != "equal" and b - a <= MISTAKE_WORDS and d - c <= MISTAKE_WORDS:
                found[joint.join(wrong[a:b]), joint.join(right[c:d])] += 1
    return [{"wrote": wrote, "correct": correct, "count": count}
            for (wrote, correct), count in sorted(found.items(), key=lambda entry: (-entry[1], entry[0])) if count > 1][:MISTAKES]
