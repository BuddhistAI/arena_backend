"""AIs write first drafts of the texts of a paper's recordings or page images,
and answer its questions or translate its texts (``papers.ANSWER_KINDS``).

A draft is help for the person who writes the correct text; it never becomes
one here. An answer is what experts grade (``service.grades``). Which AI wrote
a text is never sent to the browser, so that the name cannot influence that
person.

A run (``DraftRun``) has a limit: the most its calls can cost, which its owner
saw before the start. Before each call the most that call can cost is held
against what is left. A call with an unknown outcome counts in full. One
failed draft never stops the others.

The site's own key pays only for administrators. Everybody else needs an own
OpenRouter key: a paper has no test, so the sponsorship of tests
(``service.funding``) does not apply.
"""
import hashlib
import io
import logging
import os
import threading
import time
import zipfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import ROUND_UP, Decimal

from fastapi import HTTPException

from models.funding import Credential
from models.platform import AnswerGrade, Draft, DraftRun, KeyAnswer, Paper, PaperTask
from models.user import ADMIN_ROLE
from ports.clock import utc_now
from ports.model_gateway import (OPENROUTER, GenerationSettings, ModelGatewayError, ModelGatewayNoVisibleAnswer)
from service import funding, media_files, platform_ai, papers
from service.platform_catalogue import LANGUAGES

logger = logging.getLogger(__name__)

PROBLEMS = ("no_answer", "failed", "interrupted", "cut", "unusable", "too_long", "too_large", "format", "unreadable")
"""Why there is no draft. The page has a sentence for each."""
OF_THE_FILE = ("too_long", "too_large", "format", "unreadable")
"""Those that trying again cannot change."""

ACTIVE = ("queued", "running")
PRACTICE, ALL = "practice", "all"
FILE = "file:"
MAX_MODELS = 6
MAX_DRAFTS = 2000
MAX_TEXT = 20000
CONCURRENCY = 4
STALE = timedelta(minutes=15)

SHORTEST_BILLED = 10
"""Some providers bill at least ten seconds."""
AUDIO_TOKENS, TEXT_TOKENS = 100, 50
"""More tokens than a second of speech takes, for models priced by the token
(Gemini counts 32 for the sound)."""
IMAGE_TOKENS = 8000
"""More than a page image and the instruction take."""
IMAGE_SETTINGS = GenerationSettings(temperature=0, max_tokens=6000, exclude_reasoning=True, reasoning_effort="low")

TEXT_SETTINGS = GenerationSettings(temperature=0, max_tokens=4096, exclude_reasoning=True, reasoning_effort="low")
TASK_SETTINGS = GenerationSettings(temperature=0, max_tokens=6000, exclude_reasoning=True, reasoning_effort="low")
TASKS = "tasks"
"""Calls with their own instruction (``service.tasks``)."""
ENVELOPE_TOKENS = 1024
"""More than a provider adds around a text."""

FIRST_SPEECH = ("openai/whisper-large-v3", "google/gemini-3.5-transcribe", "openai/gpt-transcribe", "elevenlabs/scribe-v3")
"""Offered first. Whisper has Tibetan among its languages; for the others
OpenRouter says nothing about it, so the page asks to try a few files first."""
FIRST_MAKERS = ("google/", "openai/", "anthropic/", "qwen/")
FIRST_IMAGE_PRICE = Decimal("0.000005")


def _speech_cost(prices, length):
    length = Decimal(str(max(length or media_files.MAX_SECONDS + media_files.SPARE_SECONDS, SHORTEST_BILLED)))
    return length * (Decimal(prices["second"]) + AUDIO_TOKENS * Decimal(prices["prompt"]) + TEXT_TOKENS * Decimal(prices["completion"]))


def key(case):
    """What names an example in ``Draft.media``: its file, or its id when the
    paper has no files."""
    return case.get("media") or case["id"]


def _most(kind, prices, case):
    """The most one draft can cost, in USD."""
    if kind in papers.ANSWER_KINDS:
        # A token is at least one byte.
        cost = (ENVELOPE_TOKENS + len(case["input"].encode())) * Decimal(prices["prompt"]) + TEXT_SETTINGS.max_tokens * Decimal(prices["completion"])
        return cost.quantize(Decimal("0.000001"), ROUND_UP)
    cost = _speech_cost(prices, case.get("seconds")) if kind == "recordings" else (
        IMAGE_TOKENS * Decimal(prices["prompt"]) + IMAGE_SETTINGS.max_tokens * Decimal(prices["completion"]))
    return cost.quantize(Decimal("0.000001"), ROUND_UP)


def models_for(kind, gateway):
    """The AIs that can do this kind of work, those to try first in front, as
    ``{id: {name, first, prices}}``."""
    try:
        if kind == "recordings":
            found = [(m.id, m.name, dict(second=str(m.second_price), prompt=str(m.prompt_price), completion=str(m.completion_price)))
                     for m in gateway.list_speech_models()]
            first = [identifier for identifier in FIRST_SPEECH if any(identifier == item[0] for item in found)]
        else:
            fits = _writes_text if kind in papers.ANSWER_KINDS else _reads_images
            usable = sorted((m for m in gateway.list_models() if fits(m)), key=lambda m: m.released_at, reverse=True)
            found = [(m.id, m.name, dict(prompt=str(m.prompt_price), completion=str(m.completion_price))) for m in usable]
            newest = (next((m.id for m in usable if m.id.startswith(maker) and m.prompt_price <= FIRST_IMAGE_PRICE), None)
                      for maker in FIRST_MAKERS)
            first = [identifier for identifier in newest if identifier]
    except ModelGatewayError:
        raise HTTPException(502, "The list of AIs could not be read. Try again later.") from None
    rank = {identifier: place for place, identifier in enumerate(first)}
    found.sort(key=lambda item: (rank.get(item[0], len(rank)), item[1].lower() if item[0] not in rank else ""))
    return {identifier: {"name": name, "first": identifier in rank, "prices": prices} for identifier, name, prices in found}


def _reads_images(model):
    return "image" in model.input_modalities and _writes_text(model)


def _writes_text(model):
    prices = (model.prompt_price, model.completion_price)
    return (model.provider == OPENROUTER and model.is_text_model
            # Variants such as ":free" and ":batch" answer late or not at all.
            and ":" not in model.id and all(price.is_finite() and price > 0 for price in prices))


def _chosen(paper, which):
    return [case for case in paper.cases if which == ALL or case.get("set") == papers.PRACTICE]


def _check_kind(paper):
    if paper.kind not in papers.MEDIA_KINDS | papers.ANSWER_KINDS:
        raise HTTPException(422, "AIs write drafts only for recordings and page images, and answers only for questions and translations.")


def payer(db, user):
    """``personal``, ``platform`` or None when nobody pays yet."""
    if user.role == ADMIN_ROLE:
        return "platform"
    key = db.get(Credential, funding.scope_for(user.id))
    return "personal" if key and key.ciphertext else None


def options(db, paper, user, gateway):
    """What the owner chooses from, with the most each AI can cost. That is
    the cost for all files, also when some drafts exist: a lower one would
    tell which AI is behind a draft that failed."""
    _check_kind(paper)
    found = models_for(paper.kind, gateway)
    sets = {which: _chosen(paper, which) for which in (PRACTICE, ALL)}
    return {"payer": payer(db, user), "max_models": MAX_MODELS, "files": {which: len(cases) for which, cases in sets.items()},
            "models": [{"id": identifier, "name": model["name"], "first": model["first"],
                        "most_usd": {which: float(sum((_most(paper.kind, model["prices"], case) for case in cases), Decimal(0)))
                                     for which, cases in sets.items()}} for identifier, model in found.items()]}


def _pay(db, run, user, now):
    run.source = payer(db, user)
    if run.source is None:
        raise HTTPException(402, "Add your own OpenRouter key first: it pays for the AIs.")
    if run.source == "personal":
        run.key_version = funding.credential(db, funding.scope_for(user.id)).version
        return
    most = Decimal(str(platform_ai.limits()["max_run_usd"]))
    if run.budget_usd > most:
        raise HTTPException(422, f"One start can cost at most ${most:.2f}. Choose fewer AIs or fewer files.")
    platform_ai._reserve_budget(db, user, run.budget_usd, now)


def start(db, paper, body, user, now, gateway):
    """Queue the drafts that do not exist yet. ``paper`` is locked.

    With ``body.again`` these are the ones that failed or were not written;
    the owner does not name their AIs, because the site does not tell them."""
    _check_kind(paper)
    known = db.get(DraftRun, body.request_id)
    if known:
        if known.paper_id != paper.id or known.created_by != user.id:
            raise HTTPException(409, "Request ID already used.")
        return known
    if db.query(DraftRun.id).filter(DraftRun.paper_id == paper.id, DraftRun.status.in_(ACTIVE)).first():
        raise HTTPException(409, "The AIs are already at work.")
    if payer(db, user) is None:
        raise HTTPException(402, "Add your own OpenRouter key first: it pays for the AIs.")
    offered = models_for(paper.kind, gateway)
    cases = {key(case): case for case in paper.cases}
    rows = {(row.media, row.writer): row for row in db.query(Draft).filter_by(paper_id=paper.id)}
    unfinished = [pair for pair, row in rows.items() if row.status != "done"]
    if body.again:
        wanted = [pair for pair in unfinished if _can_try(rows[pair]) and pair[1] in offered and pair[0] in cases]
    else:
        if any(identifier not in offered for identifier in body.model_ids):
            raise HTTPException(422, "One of these AIs is not offered any more. Choose again.")
        wanted = [(key(case), identifier) for case in _chosen(paper, body.files) for identifier in body.model_ids
                  if (key(case), identifier) not in rows or rows[key(case), identifier].status != "done"]
    if not wanted:
        raise HTTPException(409, "These drafts are there already.")
    if len(wanted) > MAX_DRAFTS:
        raise HTTPException(422, f"One start can write at most {MAX_DRAFTS:,} drafts. Choose fewer AIs or fewer files.")
    names = {identifier for _, identifier in wanted}
    run = DraftRun(id=body.request_id, paper_id=paper.id, created_by=user.id, status="queued", created_at=now, updated_at=now,
                   models={identifier: {**offered[identifier]["prices"], "name": offered[identifier]["name"]} for identifier in names}, spent_usd=0, unknown_usd=0)
    most = {(media, writer): _most(paper.kind, offered[writer]["prices"], cases[media]) for media, writer in wanted}
    run.budget_usd = sum(most.values(), Decimal(0))
    if run.budget_usd > body.max_usd + Decimal("0.000001"):
        raise HTTPException(409, "The price has changed. Check the new cost and start again.")
    _pay(db, run, user, now)
    db.add(run)
    db.flush()
    for pair in unfinished:
        if pair not in most and not body.again:
            db.delete(rows[pair])
    for (media, writer), cost in most.items():
        row = rows.get((media, writer)) or Draft(paper_id=paper.id, media=media, writer=writer)
        row.run_id, row.status, row.output, row.problem, row.cost_usd = run.id, "waiting", None, None, None
        row.most_usd, row.updated_at = cost, now
        db.add(row)
    db.commit()
    return run


def stop(db, paper, now):
    """No further call starts. Calls on their way still end, are paid and
    keep their text."""
    run = _latest(db, paper.id, lock=True)
    if run and run.status in ACTIVE:
        run.cancel_requested = True
        if run.status == "queued":
            run.status, run.completed_at = "cancelled", now
        db.commit()


def _latest(db, paper_id, lock=False):
    query = db.query(DraftRun).filter_by(paper_id=paper_id, purpose="drafts").order_by(DraftRun.created_at.desc())
    return (query.with_for_update() if lock else query).first()


def add_file(db, paper, name, content, filename, now):
    """Texts by an AI that is not on OpenRouter, as a table with ``file`` and
    ``text``, or ``question`` (or its ``id``) and ``answer`` for a paper
    without files. The same name again replaces its texts."""
    _check_kind(paper)
    files = paper.kind in papers.MEDIA_KINDS
    column = "file" if files else "question"
    known = {} if files else {case["input"].strip(): case["id"] for case in paper.cases}
    known.update((key(case), key(case)) for case in paper.cases)
    texts = {}
    for number, row in enumerate(papers._rows(content, filename), 1):
        media = papers._named(row, papers.MEDIA if files else ("id", "question", "input")) if isinstance(row, dict) else None
        if not files and media is not None:
            media = str(media).strip()
        text = papers._named(row, ("text", "draft", "prediction", "output", *papers.ANSWER)) if isinstance(row, dict) else None
        if not isinstance(media, str):
            raise HTTPException(422, f'Row {number} needs its {"file name" if files else "question"}, in the column "{column}".')
        if media not in known:
            raise HTTPException(422, f'Row {number}: this paper has no {column} "{media[:200]}".')
        media = known[media]
        if media in texts:
            raise HTTPException(422, f'Row {number}: "{media[:200]}" is in the table twice.')
        if text is None or not str(text).strip():
            continue
        if len(str(text)) > MAX_TEXT:
            raise HTTPException(422, f"Row {number}: a text can have at most {MAX_TEXT:,} characters.")
        texts[media] = str(text).strip()
    if not texts:
        raise HTTPException(422, 'The table has no texts. It needs the columns ' + ('"file" and "text".' if files else '"question" and "answer".'))
    writer = FILE + name
    rows = {row.media: row for row in db.query(Draft).filter_by(paper_id=paper.id, writer=writer)}
    changed = [rows[media].id for media, text in texts.items() if media in rows and rows[media].output != text]
    if changed and (db.query(AnswerGrade.id).filter(AnswerGrade.draft_id.in_(changed)).first()
                    or db.query(KeyAnswer.id).filter(KeyAnswer.draft_id.in_(changed)).first()):
        raise HTTPException(409, "People have graded some of these answers. Send the new ones in under another name.")
    if changed:
        from service import answer_judge
        answer_judge.forget(db, changed)
    for media, text in texts.items():
        row = rows.get(media) or Draft(paper_id=paper.id, media=media, writer=writer)
        row.status, row.output, row.updated_at = "done", text, now
        db.add(row)
    db.commit()


def read(db, paper):
    """The drafts of every file under letters. The letters follow an order
    that has nothing to do with the AIs' names and differs from file to file."""
    _check_kind(paper)
    run = _latest(db, paper.id)
    rows = db.query(Draft).filter_by(paper_id=paper.id).all()
    by_file = {}
    for row in in_order(rows):
        by_file.setdefault(row.media, []).append(row)
    left = [row for row in rows if _can_try(row)]
    return {
        "run": run and {"status": run.status, "stopping": run.cancel_requested and run.status in ACTIVE,
                        "spent_usd": float(run.spent_usd), "budget_usd": float(run.budget_usd), "cost_complete": run.cost_complete},
        "total": len(rows), "ready": sum(row.status == "done" for row in rows), "failed": sum(row.status == "failed" for row in rows),
        "again": len(left), "again_usd": float(sum((row.most_usd for row in left), Decimal(0))),
        "files": [{"file": key(case), "question": case["input"] if paper.kind in papers.ANSWER_KINDS else None,
                   "set": case.get("set", papers.TEST), "drafts": [
            {"label": letter(place), "status": row.status, "text": row.output, "problem": row.problem}
            for place, row in enumerate(by_file[key(case)])]} for case in paper.cases if key(case) in by_file],
    }


def in_order(rows):
    """The order of the letters."""
    return sorted(rows, key=lambda row: hashlib.sha256(f"{row.id}".encode()).hexdigest())


def _can_try(row):
    return row.status in ("waiting", "failed") and row.problem not in OF_THE_FILE


def letter(place):
    return chr(65 + place) if place < 26 else str(place + 1)


def clear(db, paper):
    """The files are gone, so their drafts go too. A run that is at work ends
    before its next call; its row stays, with what was spent."""
    db.query(DraftRun).filter(DraftRun.paper_id == paper.id, DraftRun.status == "queued").update(
        {"status": "cancelled", "completed_at": utc_now()}, synchronize_session=False)
    db.query(DraftRun).filter(DraftRun.paper_id == paper.id, DraftRun.status == "running").update(
        {"cancel_requested": True}, synchronize_session=False)
    db.query(PaperTask).filter_by(paper_id=paper.id).delete(synchronize_session=False)
    db.query(Draft).filter_by(paper_id=paper.id).delete(synchronize_session=False)


class DraftWorker:
    """Writes the drafts of one run after the other, a few at a time."""

    def __init__(self, session_factory, gateway, storage, clock=utc_now):
        """``gateway`` and ``storage`` are factories."""
        self.session_factory, self.gateway, self.storage, self.clock = session_factory, gateway, storage, clock

    def drain(self):
        while (identifier := self._claim()) is not None:
            self._process(identifier)

    def _claim(self):
        with self.session_factory() as db:
            for run in db.query(DraftRun).filter(DraftRun.status == "running", DraftRun.updated_at < self.clock() - STALE).with_for_update(skip_locked=True):
                # The process that ran it is gone. What its open calls cost is unknown.
                for row in db.query(_table(run)).filter_by(run_id=run.id, status="running"):
                    row.status, row.problem = "failed", "interrupted"
                    run.unknown_usd += row.most_usd
                run.status = "queued"
            db.flush()
            run = (db.query(DraftRun).filter_by(status="queued").order_by(DraftRun.created_at)
                   .with_for_update(skip_locked=True).first())
            if run:
                run.status, run.updated_at = "running", self.clock()
            db.commit()
            return run.id if run else None

    def _process(self, identifier):
        try:
            status = self._write(identifier)
        except Exception:  # noqa: BLE001  the drafts that exist stay, the others can be tried again
            logger.exception("Draft run %s failed", identifier)
            status = "failed"
        with self.session_factory() as db:
            run = db.get(DraftRun, identifier, with_for_update=True)
            for row in db.query(_table(run)).filter_by(run_id=identifier, status="running"):
                row.status, row.problem = "failed", "interrupted"
                run.unknown_usd += row.most_usd
            run.status, run.completed_at, run.updated_at = status, self.clock(), self.clock()
            db.commit()

    def _write(self, identifier):
        with self.session_factory() as db:
            run = db.get(DraftRun, identifier)
            paper = db.get(Paper, run.paper_id)
            tasks = _table(run) is PaperTask
            answers = tasks or paper.kind in papers.ANSWER_KINDS
            if paper.status != "active" or not (answers or paper.media_key):
                return "cancelled"
            kind, stored, prices = paper.kind, paper.media_key, run.models
            language = (paper.input_language, paper.output_language) if answers else paper.input_language
            if tasks:
                from service.tasks import settings
                kind, language = TASKS, settings(run.purpose)
                rows = db.query(PaperTask).filter_by(run_id=identifier, status="waiting").order_by(PaperTask.subject, PaperTask.id).all()
                questions = {row.id: (row.prompt, row.system) for row in rows}
                waiting = [(row.id, row.id, row.writer, row.most_usd) for row in rows]
            else:
                questions = {key(case): (case["input"], None) for case in paper.cases} if answers else {}
                waiting = [(row.id, row.media, row.writer, row.most_usd)
                           for row in db.query(Draft).filter_by(run_id=identifier, status="waiting").order_by(Draft.media, Draft.writer)]
            client = (funding.gateway(funding.credential(db, funding.scope_for(run.created_by), run.key_version))
                      if run.source == "personal" else self.gateway())
        calls, loaded = {}, {}
        with (nullcontext() if answers else zipfile.ZipFile(io.BytesIO(self.storage().get(stored)))) as source, ThreadPoolExecutor(CONCURRENCY) as pool:
            ended = None
            while True:
                while waiting and not ended and len(calls) < CONCURRENCY:
                    draft, media, writer, most = waiting[0]
                    ended = self._may_call(identifier, most, sum(call[1] for call in calls.values()))
                    if ended:
                        break
                    waiting.pop(0)
                    try:
                        # Drafts of one file follow each other: read it once.
                        if media not in loaded:
                            loaded = {media: questions[media] if answers else media_files.load(source, kind, media)}
                        content = loaded[media]
                    except media_files.UnusableFile as exc:
                        self._save(identifier, draft, problem=exc.problem, cost=Decimal(0))
                        continue
                    if not self._mark_running(draft, PaperTask if tasks else Draft):
                        ended = "cancelled"  # the paper's files were replaced or deleted
                        break
                    calls[pool.submit(self._call, client, kind, language, writer, prices[writer], *content)] = (draft, most)
                if not calls:
                    return ended or "completed"
                done, _ = wait(calls, return_when=FIRST_COMPLETED)
                for call in done:
                    draft, most = calls.pop(call)
                    self._save(identifier, draft, most=most, **call.result())

    def _may_call(self, identifier, most, open_usd):
        """None, or how the run ends."""
        with self.session_factory() as db:
            run = db.get(DraftRun, identifier)
            if run.cancel_requested or run.status != "running":
                return "cancelled"
            return "budget_exhausted" if run.spent_usd + run.unknown_usd + open_usd + most > run.budget_usd else None

    def _mark_running(self, draft, table):
        with self.session_factory() as db:
            changed = db.query(table).filter_by(id=draft, status="waiting").update({"status": "running", "updated_at": self.clock()})
            db.commit()
            return bool(changed)

    @staticmethod
    def _call(client, kind, language, writer, prices, content, form):
        """What to save. A cost of None means that it is unknown."""
        try:
            if kind == "recordings":
                answer = client.transcribe(writer, content, form, language.split("-")[0] if language else None)
            elif kind == TASKS:
                answer = client.complete(writer, form, content, priced(language, prices))
            elif kind in papers.ANSWER_KINDS:
                answer = client.complete(writer, _answer_instruction(kind, *language), content, priced(TEXT_SETTINGS, prices))
            else:
                settings = priced(IMAGE_SETTINGS, prices)
                answer = client.read_image(writer, _instruction(language), content, form, settings)
        except ModelGatewayNoVisibleAnswer as exc:
            return dict(problem="no_answer", cost=exc.completion.usage.cost_usd)
        except ModelGatewayError as exc:
            logger.warning("A draft by %s failed: %s", writer, exc)
            return dict(problem="failed", cost=None)
        except Exception:  # noqa: BLE001  whatever it is, the other drafts go on
            logger.exception("A draft by %s failed", writer)
            return dict(problem="failed", cost=None)
        cost = answer.usage.cost_usd
        if answer.usage.finish_reason == "length" or len(answer.output) > MAX_TEXT:
            return dict(problem="cut", cost=cost)
        return dict(text=answer.output.strip(), cost=cost) if answer.output.strip() else dict(problem="no_answer", cost=cost)

    def _save(self, identifier, draft, *, text=None, problem=None, cost=None, most=Decimal(0)):
        now = self.clock()
        with self.session_factory() as db:
            paper_id, purpose = db.query(DraftRun.paper_id, DraftRun.purpose).filter_by(id=identifier).one()
            if purpose != "drafts":
                # What is written belongs to the paper. Whoever replaces its
                # questions locks the paper and then the run, so do the same.
                db.get(Paper, paper_id, with_for_update=True)
            # The run keeps the cost even if the paper was deleted meanwhile.
            run = db.get(DraftRun, identifier, with_for_update=True)
            if cost is None:
                run.unknown_usd += most
            else:
                run.spent_usd += cost
            run.updated_at = now
            row = db.get(_table(run), draft)
            if row:
                if text is not None and run.purpose != "drafts":
                    from service import tasks
                    problem = tasks.use(db, run, row, text, now)
                row.status, row.output, row.problem, row.cost_usd = "failed" if problem else "done", text, problem, cost
                row.updated_at = now
            db.commit()


def _table(run):
    return Draft if run.purpose == "drafts" else PaperTask


def priced(settings, prices):
    """The settings with the prices of the start as the most a provider may ask."""
    return replace(settings, max_prompt_price=Decimal(prices["prompt"]), max_completion_price=Decimal(prices["completion"]))


def language_name(code):
    return {item["code"]: item["label"] for item in LANGUAGES}.get(code, code)


def _answer_instruction(kind, source, target):
    if kind == "translations":
        return (f"Translate the text from {language_name(source)} into {language_name(target)}. Keep its meaning exactly. "
                "Answer with the translation only.")
    return (f"Answer the question in {language_name(target)}. Be correct and complete, but short. Say so where you are not sure. "
            "Answer with the answer only.")


def _instruction(language):
    name = language_name(language)
    return (f"Write out the text on this page image. The language is {name}. Copy it exactly as it is written, in its own "
            "script and with its line breaks. Do not translate, correct, explain or add anything. Answer with the text only.")


def start_worker():
    if os.getenv("ENABLE_AI_VOTING_WORKER", "true").lower() != "true":
        return
    from database import SessionLocal
    from ports.model_gateway import get_model_gateway
    from ports.object_storage import get_object_storage
    worker = DraftWorker(SessionLocal, get_model_gateway, get_object_storage)

    def loop():
        while True:
            time.sleep(3)
            try:
                worker.drain()
            except Exception:  # noqa: BLE001  e.g. the database is away; queued runs wait in it
                logger.exception("The draft worker could not work")
    threading.Thread(target=loop, daemon=True, name="draft-worker").start()
