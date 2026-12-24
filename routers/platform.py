"""Find AI, Evaluate AI, Studio, Resources and Support API.

These routes add user-owned orchestration and discovery around the existing
engines. An uploaded file, AI run or funding pledge is never reported as a
completed result before that action actually completes.
"""
import json
import zipfile
from collections import Counter
from pydantic import BaseModel, ValidationError
import uuid
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy.orm import Session

from auth import authenticate, get_optional_user, require_signed_in_admin
from database import get_db
from models import ArenaChallenge, Submission, User
from models.platform import Evaluation, AiRun, CaseContribution, DatasetVersion, ResourceSuggestion
from models.user import ADMIN_ROLE
from ports.clock import Clock, get_clock
from ports.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway, get_model_gateway_lazily
from ports.object_storage import ObjectStorage, get_object_storage, get_object_storage_lazily
from ports.skill_source import SkillSource, SkillSourceError, SkillSourceNotFound, get_skill_source
from schemas.arena_model import OpenRouterListRead, OpenRouterModelRead
from schemas.platform import AiRunCreate, BudgetUpdate, EvaluationCreate, EvaluationPatch, MemberAdd, ModelAssistantRequest, ModelSuggestionRequest, DraftsStart, GradesSave, KeyConfirm, KeyStart, ChoicesConfirm, ChoicesStart, JudgeStart, JudgeUse, PaperCreate, PaperPatch, PledgeCreate, TextCheck, TextSave, ResourceCreate, ResourceStatus, ResourceWrite, Review, TermCreate, TermNames
from service import arena_model_pool, arena_skills, platform_access as access, platform_ai as ai, platform_catalogue as catalogue, platform_community as community, platform_evaluations as evaluations
from service.challenge_data import media_archive_size_limit
from service import reviewer_photos, scholar
from service import model_advisor as advisor, model_assistant as assistant, source_keys
from service import platform_evidence as evidence
from service import platform_terms as terms
from service import answer_judge, answer_key, choices, corrections, drafts, grades, media_files, tasks, papers, studio_translation
from service.submission_download import DownloadNotFound, presigned_download_url

from service.funding import catalogue as provider_catalogue
from routers.funding import router as funding_router
from routers.private_comparisons import router as private_router
from routers.platform_forms import router as forms_router
router = APIRouter(prefix="/platform", tags=["platform"])
router.include_router(funding_router)
router.include_router(private_router)
router.include_router(forms_router)
DB = Annotated[Session, Depends(get_db)]
Viewer = Annotated[Optional[User], Depends(get_optional_user)]
Actor = Annotated[User, Depends(authenticate)]
Admin = Annotated[User, Depends(require_signed_in_admin)]
Now = Annotated[Clock, Depends(get_clock)]


SKILL_ERRORS = (arena_skills.InvalidSkillLink, arena_skills.InvalidSkill, SkillSourceError)


def _skill_failed(exc: Exception) -> HTTPException:
    """The answer to a skill on GitHub that could not be imported."""
    if isinstance(exc, (arena_skills.InvalidSkillLink, arena_skills.InvalidSkill)):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, SkillSourceNotFound):
        return HTTPException(
            status_code=404,
            detail="GitHub has no repo, branch or folder at this link, or the repo is private.",
        )
    return HTTPException(status_code=502, detail=f"GitHub could not be read: {exc}")


def _provider_error(exc):
    # Provider error strings can contain URLs/headers. Keep the public error
    # concrete without serializing transport details.
    if isinstance(exc, arena_model_pool.ModelNotOffered):
        return HTTPException(422, "One or more selected model ids are not offered as text models by the configured providers.")
    return HTTPException(502, "The configured inference provider could not complete this request. Try again later.")


def _translate_questions(background_tasks: BackgroundTasks, db, evaluation, gateway_factory, clock) -> int:
    """Translate the questions there in one language only, after the response
    is sent. Returns how many."""
    import database

    evaluation_id = evaluation.id
    ids = studio_translation.begin(db, evaluation, clock())
    if ids:
        background_tasks.add_task(studio_translation.run, database.SessionLocal, gateway_factory, evaluation_id, ids, clock)
    return len(ids)


@router.get("/options")
def filter_options(db: DB, user: Viewer):
    return {**catalogue.options(db, user), "ai_limits": ai.limits()}


@router.post("/terms")
def term_create(body: TermCreate, db: DB, user: Actor, clock: Now):
    """Add a task or context tag with its name in each UI language. A name
    that an existing one already has returns that one (``existing``) instead."""
    entries = catalogue.all_visible(db, user)
    visible = {e.task for e in entries} if body.kind == "task" else {tag for e in entries for tag in e.tags}
    return terms.create(db, user, body.kind, body.names, body.source_language, visible, clock())


@router.patch("/terms/{kind}/{key:path}")
def term_update(kind: str, key: str, body: TermNames, db: DB, user: Actor, clock: Now):
    return terms.update(db, user, kind, key, body.names, clock())


@router.get("/terms")
def term_overview(db: DB, _admin: Admin):
    """Every task and tag with the UI languages it has no name in yet."""
    return terms.overview(db)


def filters(q: Optional[str] = Query(None, max_length=300), input_language: Optional[str] = Query(None, max_length=40),
            output_language: Optional[str] = Query(None, max_length=40), tags: Optional[str] = Query(None, max_length=3000),
            tag: Optional[list[str]] = Query(None),
            task: Optional[list[str]] = Query(None, description="A task id; repeat it to choose several tasks."),
            method: Optional[str] = Query(None, pattern="^(human|ai|script)$"), mine: bool = False,
            owned: bool = Query(False, description="Only evaluations the signed-in person created, also for an administrator."),
            sort: Optional[str] = Query(None, pattern="^updated$", description="updated: the most recently changed first."),
            active: bool = Query(False, description="Leave out archived evaluations."),
            voted: bool = Query(False, description="Only evaluations the signed-in person has voted in."),
            exclude: Optional[str] = Query(None, max_length=100, description="Leave out this evaluation id, and do not count it."),
            limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
    if tag and (len(tag) > 30 or any(len(value) > 80 for value in tag)):
        raise HTTPException(422, "Choose at most 30 context tags of 80 characters each.")
    if task and (len(task) > 20 or any(len(value) > 80 for value in task)):
        raise HTTPException(422, "Choose at most 20 tasks of 80 characters each.")
    return dict(q=q, input_language=input_language, output_language=output_language, tags=tag if tag is not None else tags,
                task=task, method=method, mine=mine, owned=owned, sort=sort, active=active, voted=voted, exclude=exclude, limit=limit, offset=offset)


@router.get("/evaluations")
def evaluation_list(db: DB, user: Viewer, selection: dict = Depends(filters), ranked_only: bool = False,
                    unranked_only: bool = Query(False, description="Only evaluations with no ranking this viewer may see."),
                    per_method: bool = Query(False, description="List an evaluation once for each of its methods, with that method's results.")):
    return catalogue.list_evaluations(db, user, **selection, ranked_only=ranked_only,
                                      unranked_only=unranked_only, per_method=per_method)


@router.get("/discovery")
def discovery(db: DB, user: Viewer, selection: dict = Depends(filters), ranked_only: bool = True):
    return catalogue.list_evaluations(db, user, **selection, ranked_only=ranked_only)


@router.get("/discovery/tasks")
def discovery_tasks(db: DB, clock: Now):
    """The tasks that have at least one result everyone may see, with how
    many such evaluations each has. Built for every visitor alike and kept
    for a few minutes."""
    return catalogue.ranked_tasks(db, clock())


@router.get("/models", response_model=OpenRouterListRead)
def models(_user: Actor, db: DB, gateway: ModelGateway = Depends(get_model_gateway)):
    try:
        from service.funding import catalogue as model_catalogue
        offered = arena_model_pool.offered_models(model_catalogue(db, _user, gateway))
    except ModelGatewayError as exc:
        raise _provider_error(exc) from None
    return OpenRouterListRead(models=[OpenRouterModelRead.from_model(model) for model in offered])


def _draft(db, user, gateway, context) -> "advisor.Draft":
    details = context.source_details.stored() if context.source_details else None
    return advisor.Draft(task=context.task, input_language=context.input_language, output_language=context.output_language,
                         methods=tuple(context.methods), needs_tools=context.needs_tools,
                         source_keys=source_keys.for_draft(db, user, gateway, details))


@router.post("/model-suggestions")
def model_suggestions(body: ModelSuggestionRequest, db: DB, user: Actor, clock: Now, gateway: ModelGateway = Depends(get_model_gateway)):
    """Models to compare and, for AI grading, judges, each with its reason.
    Comes from the live model list and results this user may see; no LLM."""
    try:
        offered = provider_catalogue(db, user, gateway)
        result = advisor.suggest(db, user, offered, _draft(db, user, gateway, body.context), now=clock(), goal=body.goal,
                                 budget_usd=body.budget_usd, include_ids=body.include_ids, exclude_ids=body.exclude_ids,
                                 count=body.count, usage=advisor.public_usage(db))
    except ModelGatewayError as exc:
        raise _provider_error(exc) from None
    return result.as_dict()


@router.post("/model-assistant")
def model_assistant(body: ModelAssistantRequest, db: DB, user: Actor, clock: Now, gateway: ModelGateway = Depends(get_model_gateway)):
    """One reply of the step-3 model assistant. Every model it shows comes
    from ``model_suggestions``' engine; the platform pays, within a daily cap."""
    return assistant.reply(db, user, gateway, body, now=clock())


@router.get("/models/public-usage")
def public_usage(db: DB, user: Actor):
    """Count public evaluation selections, not private activity or provider traffic."""
    counts = Counter()
    rows = db.query(Evaluation.model_ids).filter_by(
        status="published", participant_access="public", result_visibility="public"
    )
    for (ids,) in rows.yield_per(200):
        counts.update(set(ids or []))
    return dict(counts)


def _questions(file: UploadFile):
    rows = evaluations.parse_cases(file.file.read(evaluations.MAX_CONTRIBUTION_BYTES + 1),
                                   file.filename, voting=True)
    if len({row["input"] for row in rows}) != len(rows):
        raise HTTPException(422, "Remove duplicate questions or examples before uploading.")
    return rows


@router.post("/question-preview")
def question_preview(user: Actor, file: UploadFile = File(...)):
    """Validate using the same parser as creation without storing user inputs."""
    rows = _questions(file)
    return catalogue.question_stats(rows)


@router.post("/evaluations/with-inputs", status_code=201)
def create_with_inputs(db: DB, user: Actor, clock: Now, setup: str = Form(...),
                       inputs_file: UploadFile = File(...),
                       category_id: Optional[uuid.UUID] = Form(None),
                       ground_truth_file: Optional[UploadFile] = File(None),
                       media_archive_file: Optional[UploadFile] = File(None),
                       storage_factory=Depends(get_object_storage_lazily),
                       max_media_bytes: int = Depends(media_archive_size_limit)):
    """Create a draft and its owner's first dataset together. Never start inference."""
    try:
        body = EvaluationCreate.model_validate_json(setup)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_input=False, include_context=False, include_url=False)) from None
    if body.paper_id:
        raise HTTPException(422, "A test takes its questions from the exam paper or from a file, not both.")
    now = clock()
    if body.methods == ["script"]:
        if not category_id or not body.scorer or not ground_truth_file:
            raise HTTPException(422, "Choose a scoring method, category and reference answers.")
        row = evaluations.create(db, body, user, now, commit=False)
        row = evaluations.configure_benchmark(
            db, row, user, now, storage_factory(), category_id=category_id,
            scorer_name=body.scorer.name, scorer_params=json.dumps(body.scorer.params),
            inputs=inputs_file.file.read(10 * 1024 * 1024 + 1),
            ground_truth=ground_truth_file.file.read(10 * 1024 * 1024 + 1),
            media_archive=media_archive_file.file if media_archive_file else None,
            max_media_bytes=max_media_bytes)
    else:
        if ground_truth_file or media_archive_file or category_id:
            raise HTTPException(422, "For voting, include references in the question file.")
        rows = _questions(inputs_file)
        if body.reference_mode == "reference" and any("reference" not in row for row in rows):
            raise HTTPException(422, "Provide a reference answer for every question.")
        row = evaluations.create(db, body, user, now, commit=False)
        row.dataset_version = 1
        db.add(DatasetVersion(evaluation_id=row.id, version=1, cases=rows, created_by=user.id, created_at=now))
        db.commit()
    return catalogue.describe(db, row, user, detail=True)


@router.get("/papers")
def paper_list(db: DB, user: Viewer):
    """Your exam papers, then those shared with everyone."""
    return papers.listing(db, user)


def _question_file(file: UploadFile):
    return file.file.read(papers.MAX_QUESTIONS_BYTES + 1), file.filename


@router.post("/papers", status_code=201)
def create_paper(db: DB, user: Actor, clock: Now, setup: str = Form(...), questions_file: UploadFile = File(...),
                 media_file: Optional[UploadFile] = File(None), storage_factory=Depends(get_object_storage_lazily),
                 max_media_bytes: int = Depends(media_archive_size_limit)):
    try:
        body = PaperCreate.model_validate_json(setup)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_input=False, include_context=False, include_url=False)) from None
    paper = papers.create(db, body, *_question_file(questions_file), media_file.file if media_file else None,
                          user, clock(), storage_factory, max_media_bytes)
    return papers.read(db, paper, user, detail=True)


@router.get("/papers/{paper_id}")
def read_paper(paper_id: uuid.UUID, db: DB, user: Viewer):
    return papers.read(db, papers.lookup(db, paper_id, user), user, detail=True)


@router.patch("/papers/{paper_id}")
def update_paper(paper_id: uuid.UUID, body: PaperPatch, db: DB, user: Actor, clock: Now):
    paper = papers.lookup(db, paper_id, user, manage=True, lock=True)
    return papers.read(db, papers.patch(db, paper, body, clock()), user, detail=True)


@router.post("/papers/{paper_id}/questions")
def replace_paper_questions(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now, questions_file: UploadFile = File(...),
                            note: str = Form("", max_length=500),
                            media_file: Optional[UploadFile] = File(None), storage_factory=Depends(get_object_storage_lazily),
                            max_media_bytes: int = Depends(media_archive_size_limit)):
    """New questions in place of the old ones, as the next version. Tests
    made before keep their own copy."""
    paper = papers.lookup(db, paper_id, user, manage=True, lock=True)
    paper = papers.replace_questions(db, paper, *_question_file(questions_file), media_file.file if media_file else None,
                                     clock(), storage_factory, max_media_bytes, note.strip())
    return papers.read(db, paper, user, detail=True)


@router.post("/papers/{paper_id}/answers")
def add_paper_answers(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now, answers_file: UploadFile = File(...),
                      note: str = Form("", max_length=500)):
    """Add or correct the texts of page images or recordings, as the next
    version. The files, and the examples the table does not name, stay."""
    paper = papers.lookup(db, paper_id, user, manage=True, lock=True)
    paper = papers.add_answers(db, paper, *_question_file(answers_file), clock(), note.strip())
    return papers.read(db, paper, user, detail=True)


@router.get("/papers/{paper_id}/drafts")
def read_drafts(paper_id: uuid.UUID, db: DB, user: Actor):
    """The AIs' drafts for the owner, without the names of the AIs."""
    return drafts.read(db, papers.lookup(db, paper_id, user, manage=True))


@router.get("/papers/{paper_id}/drafts/options")
def draft_options(paper_id: uuid.UUID, db: DB, user: Actor, gateway: ModelGateway = Depends(get_model_gateway)):
    return drafts.options(db, papers.lookup(db, paper_id, user, manage=True), user, gateway)


@router.post("/papers/{paper_id}/drafts", status_code=202)
def start_drafts(paper_id: uuid.UUID, body: DraftsStart, db: DB, user: Actor, clock: Now,
                 gateway: ModelGateway = Depends(get_model_gateway)):
    """Spends money: at most ``max_usd``."""
    paper = papers.lookup(db, paper_id, user, manage=True, lock=True)
    drafts.start(db, paper, body, user, clock(), gateway)
    return drafts.read(db, paper)


@router.post("/papers/{paper_id}/drafts/stop")
def stop_drafts(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    paper = papers.lookup(db, paper_id, user, manage=True)
    drafts.stop(db, paper, clock())
    return drafts.read(db, paper)


@router.post("/papers/{paper_id}/drafts/file")
def add_draft_file(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now, drafts_file: UploadFile = File(...),
                   name: str = Form(..., min_length=1, max_length=120)):
    """Texts by an AI that this site cannot call."""
    if not name.strip():
        raise HTTPException(422, "Give the AI a name.")
    paper = papers.lookup(db, paper_id, user, manage=True, lock=True)
    drafts.add_file(db, paper, name.strip(), *_question_file(drafts_file), clock())
    return drafts.read(db, paper)


@router.get("/papers/{paper_id}/texts")
def read_texts(paper_id: uuid.UUID, db: DB, user: Actor):
    """How far the correction is, for the owner and the people who check."""
    paper, role = corrections.lookup(db, paper_id, user)
    return corrections.read(db, paper, user, role)


@router.get("/papers/{paper_id}/texts/item")
def read_text(paper_id: uuid.UUID, db: DB, user: Actor, file: str = Query(..., max_length=1000)):
    paper, role = corrections.lookup(db, paper_id, user)
    return corrections.item(db, paper, user, role, file)


@router.get("/papers/{paper_id}/texts/media")
def read_text_media(paper_id: uuid.UUID, db: DB, user: Actor, file: str = Query(..., max_length=1000),
                    storage: ObjectStorage = Depends(get_object_storage)):
    """One recording or page image. A checker gets only those they may check."""
    paper, role = corrections.lookup(db, paper_id, user)
    corrections.item(db, paper, user, role, file)
    if not paper.media_key:
        raise HTTPException(404, "This paper has no files.")
    kind, key = paper.kind, paper.media_key
    db.close()  # the download can take long
    try:
        with storage.open(key) as stored, zipfile.ZipFile(stored) as source:
            content, media_type = media_files.shown(source, kind, file)
    except media_files.UnusableFile:
        raise HTTPException(422, "This file cannot be shown here.") from None
    return Response(content, media_type=media_type, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/papers/{paper_id}/texts")
def save_text(paper_id: uuid.UUID, body: TextSave, db: DB, user: Actor, clock: Now):
    """Keep one text of the owner, finished or not. A page that has not read
    the latest ``revision`` gets 409."""
    paper = _corrected(db, paper_id, user)
    row = corrections.save(db, paper, body, user, clock())
    return {"revision": row.revision, "status": row.status, "check": row.check_status}


@router.post("/papers/{paper_id}/texts/check")
def check_text(paper_id: uuid.UUID, body: TextCheck, db: DB, user: Actor, clock: Now):
    """What a second person makes of a finished text."""
    paper, role = corrections.lookup(db, paper_id, user, lock=True)
    corrections.check(db, paper, body, user, clock())
    return corrections.read(db, paper, user, role)


@router.post("/papers/{paper_id}/texts/publish")
def publish_texts(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    """The finished texts become the correct texts, as the next version."""
    paper = _corrected(db, paper_id, user)
    corrections.publish(db, paper, clock())
    return papers.read(db, paper, user, detail=True)


@router.get("/papers/{paper_id}/texts/results")
def text_results(paper_id: uuid.UUID, db: DB, user: Actor):
    """The early ranking of the AIs, with their names, for the owner."""
    return corrections.results(db, _corrected(db, paper_id, user, lock=False))


@router.post("/papers/{paper_id}/checkers")
def add_checker(paper_id: uuid.UUID, body: MemberAdd, db: DB, user: Actor, clock: Now):
    paper = _corrected(db, paper_id, user)
    corrections.add_checker(db, paper, body, user, clock())
    return corrections.read(db, paper, user, corrections.OWNER)


@router.delete("/papers/{paper_id}/checkers/{user_id:path}")
def remove_checker(paper_id: uuid.UUID, user_id: str, db: DB, user: Actor):
    paper = _corrected(db, paper_id, user)
    corrections.remove_checker(db, paper, user_id)
    return corrections.read(db, paper, user, corrections.OWNER)


@router.get("/papers/{paper_id}/grades")
def read_grades(paper_id: uuid.UUID, db: DB, user: Actor):
    """Every question with the person's own progress, for the owner and the
    experts they invited."""
    paper, role = grades.lookup(db, paper_id, user)
    return grades.read(db, paper, user, role)


@router.get("/papers/{paper_id}/grades/item")
def read_answers(paper_id: uuid.UUID, db: DB, user: Actor, question: str = Query(..., max_length=1000)):
    """One question with all its answers and the person's own grades."""
    paper, _ = grades.lookup(db, paper_id, user)
    return grades.item(db, paper, user, question)


@router.put("/papers/{paper_id}/grades")
def save_grades(paper_id: uuid.UUID, body: GradesSave, db: DB, user: Actor, clock: Now):
    paper, _ = grades.lookup(db, paper_id, user, lock=True)
    grades.save(db, paper, body, user, clock())
    return grades.item(db, paper, user, body.question)


@router.get("/papers/{paper_id}/grades/notes")
def read_grade_notes(paper_id: uuid.UUID, db: DB, user: Actor):
    """Every grade and note of every person, for the owner."""
    return {"items": grades.notes(db, _graded(db, paper_id, user, lock=False))}


@router.get("/papers/{paper_id}/grades/results")
def grade_results(paper_id: uuid.UUID, db: DB, user: Actor):
    """The AIs by their grades, with their names, for the owner."""
    return grades.results(db, _graded(db, paper_id, user, lock=False))


@router.post("/papers/{paper_id}/graders")
def add_grader(paper_id: uuid.UUID, body: MemberAdd, db: DB, user: Actor, clock: Now):
    paper = _graded(db, paper_id, user)
    corrections.add_checker(db, paper, body, user, clock())
    return grades.read(db, paper, user, grades.OWNER)


@router.delete("/papers/{paper_id}/graders/{user_id:path}")
def remove_grader(paper_id: uuid.UUID, user_id: str, db: DB, user: Actor):
    paper = _graded(db, paper_id, user)
    corrections.remove_checker(db, paper, user_id)
    return grades.read(db, paper, user, grades.OWNER)


@router.get("/papers/{paper_id}/key")
def read_key(paper_id: uuid.UUID, db: DB, user: Actor):
    """The questions with the state of their correct answers. An expert gets
    only those whose answers they have graded."""
    paper, role = grades.lookup(db, paper_id, user)
    return answer_key.read(db, paper, user, role)


@router.get("/papers/{paper_id}/key/options")
def key_options(paper_id: uuid.UUID, db: DB, user: Actor, gateway: ModelGateway = Depends(get_model_gateway)):
    return answer_key.options(db, _graded(db, paper_id, user, lock=False), user, gateway)


@router.post("/papers/{paper_id}/key", status_code=202)
def make_key(paper_id: uuid.UUID, body: KeyStart, db: DB, user: Actor, clock: Now, gateway: ModelGateway = Depends(get_model_gateway)):
    """Propose correct answers. With an AI it spends at most ``max_usd``."""
    paper = _graded(db, paper_id, user)
    answer_key.start(db, paper, body, user, clock(), gateway)
    return answer_key.read(db, paper, user, grades.OWNER)


@router.post("/papers/{paper_id}/key/stop")
def stop_key(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    paper = _graded(db, paper_id, user, lock=False)
    tasks.stop(db, paper, answer_key.PURPOSE, clock())
    return answer_key.read(db, paper, user, grades.OWNER)


@router.get("/papers/{paper_id}/key/item")
def read_key_item(paper_id: uuid.UUID, db: DB, user: Actor, question: str = Query(..., max_length=1000)):
    paper, role = grades.lookup(db, paper_id, user)
    return answer_key.item(db, paper, user, role, question)


@router.put("/papers/{paper_id}/key")
def confirm_key_answer(paper_id: uuid.UUID, body: KeyConfirm, db: DB, user: Actor, clock: Now):
    """A person says that an answer is correct."""
    paper, role = grades.lookup(db, paper_id, user, lock=True)
    answer_key.confirm(db, paper, body, user, role, clock())
    return answer_key.item(db, paper, user, role, body.question)


@router.post("/papers/{paper_id}/key/publish")
def publish_key(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    """The confirmed answers become the paper's answer key, as its next version."""
    paper = _graded(db, paper_id, user)
    answer_key.publish(db, paper, clock())
    return papers.read(db, paper, user, detail=True)


@router.delete("/papers/{paper_id}/key/{answer_id}", status_code=204)
def remove_key_answer(paper_id: uuid.UUID, answer_id: uuid.UUID, db: DB, user: Actor):
    answer_key.remove(db, _graded(db, paper_id, user), answer_id)


@router.get("/papers/{paper_id}/choices")
def read_choices(paper_id: uuid.UUID, db: DB, user: Actor):
    """The open questions that have multiple-choice questions, and for the
    owner how far they are."""
    paper, role = grades.lookup(db, paper_id, user)
    return choices.read(db, paper, user, role)


@router.get("/papers/{paper_id}/choices/options")
def choices_options(paper_id: uuid.UUID, db: DB, user: Actor, purpose: Literal["choices", "giveaway", "rewrite"] = "choices",
                    gateway: ModelGateway = Depends(get_model_gateway)):
    return choices.options(db, _graded(db, paper_id, user, lock=False), user, gateway, purpose)


@router.post("/papers/{paper_id}/choices", status_code=202)
def make_choices(paper_id: uuid.UUID, body: ChoicesStart, db: DB, user: Actor, clock: Now, gateway: ModelGateway = Depends(get_model_gateway)):
    """Spends money: at most ``max_usd``."""
    paper = _graded(db, paper_id, user)
    choices.start(db, paper, body, user, clock(), gateway)
    return choices.read(db, paper, user, grades.OWNER)


@router.post("/papers/{paper_id}/choices/stop")
def stop_choices(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    paper = _graded(db, paper_id, user, lock=False)
    tasks.stop(db, paper, choices.PURPOSES, clock())
    return choices.read(db, paper, user, grades.OWNER)


@router.get("/papers/{paper_id}/choices/item")
def read_choices_item(paper_id: uuid.UUID, db: DB, user: Actor, question: str = Query(..., max_length=1000)):
    paper, role = grades.lookup(db, paper_id, user)
    return choices.item(db, paper, user, role, question)


@router.put("/papers/{paper_id}/choices")
def confirm_choices(paper_id: uuid.UUID, body: ChoicesConfirm, db: DB, user: Actor, clock: Now):
    """A person says that a multiple-choice question is right."""
    paper, role = grades.lookup(db, paper_id, user, lock=True)
    return choices.item(db, paper, user, role, choices.confirm(db, paper, body, user, role, clock()))


@router.post("/papers/{paper_id}/choices/publish")
def publish_choices(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    """The confirmed questions become a paper of their own, or its next version."""
    return papers.read(db, choices.publish(db, _graded(db, paper_id, user), user, clock()), user)


@router.delete("/papers/{paper_id}/choices/{choice_id}", status_code=204)
def remove_choices(paper_id: uuid.UUID, choice_id: uuid.UUID, db: DB, user: Actor):
    choices.remove(db, _graded(db, paper_id, user), choice_id)


@router.get("/papers/{paper_id}/judge")
def read_judge(paper_id: uuid.UUID, db: DB, user: Actor):
    """The paper's AI judge for the owner: how well it agrees with people, and its scores."""
    return answer_judge.read(db, _graded(db, paper_id, user, lock=False))


@router.get("/papers/{paper_id}/judge/options")
def judge_options(paper_id: uuid.UUID, db: DB, user: Actor, purpose: Literal["trial", "judge"] = "trial", with_key: bool = False,
                  gateway: ModelGateway = Depends(get_model_gateway)):
    return answer_judge.options(db, _graded(db, paper_id, user, lock=False), user, gateway, purpose, with_key)


@router.post("/papers/{paper_id}/judge", status_code=202)
def start_judge(paper_id: uuid.UUID, body: JudgeStart, db: DB, user: Actor, clock: Now, gateway: ModelGateway = Depends(get_model_gateway)):
    """Spends money: at most ``max_usd``."""
    paper = _graded(db, paper_id, user)
    answer_judge.start(db, paper, body, user, clock(), gateway)
    return answer_judge.read(db, paper)


@router.post("/papers/{paper_id}/judge/stop")
def stop_judge(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    paper = _graded(db, paper_id, user, lock=False)
    tasks.stop(db, paper, answer_judge.PURPOSES, clock())
    return answer_judge.read(db, paper)


@router.post("/papers/{paper_id}/judge/use")
def use_judge(paper_id: uuid.UUID, body: JudgeUse, db: DB, user: Actor, clock: Now):
    """Turn the judge on, after seeing its agreement with people."""
    paper = _graded(db, paper_id, user)
    answer_judge.turn_on(db, paper, body, user, clock())
    return answer_judge.read(db, paper)


def _graded(db, paper_id, user, *, lock=True):
    """The paper with answers, for its owner only."""
    paper, role = grades.lookup(db, paper_id, user, lock=lock)
    if role != grades.OWNER:
        raise HTTPException(403, "Only the owner of this paper can do this.")
    return paper


def _corrected(db, paper_id, user, *, lock=True):
    """The paper for its owner only."""
    paper, role = corrections.lookup(db, paper_id, user, lock=lock)
    if role != corrections.OWNER:
        raise HTTPException(403, "Only the owner of this paper can do this.")
    return paper


@router.get("/papers/{paper_id}/versions/{version}")
def read_paper_version(paper_id: uuid.UUID, version: int, db: DB, user: Actor):
    return papers.read_version(db, papers.lookup(db, paper_id, user, manage=True), version)


@router.delete("/papers/{paper_id}", status_code=204)
def delete_paper(paper_id: uuid.UUID, db: DB, user: Actor, clock: Now, storage_factory=Depends(get_object_storage_lazily)):
    papers.delete(db, papers.lookup(db, paper_id, user, manage=True, lock=True), clock(), storage_factory)
    return Response(status_code=204)


def _refresh_source_keys(background_tasks: BackgroundTasks, row, gateway_factory) -> None:
    """Write the evaluation's source keys (for model suggestions) after the response."""
    import database

    if row.source_details or row.source_keys:
        background_tasks.add_task(source_keys.refresh, database.SessionLocal, gateway_factory, row.id)


@router.post("/evaluations", status_code=201)
def create_evaluation(body: EvaluationCreate, db: DB, user: Actor, clock: Now, background_tasks: BackgroundTasks,
                      gateway_factory=Depends(get_model_gateway_lazily), storage_factory=Depends(get_object_storage_lazily),
                      max_media_bytes: int = Depends(media_archive_size_limit)):
    if body.paper_id:
        row = papers.create_test(db, body, user, clock(), storage_factory, max_media_bytes)
    else:
        row = evaluations.create(db, body, user, clock())
    _refresh_source_keys(background_tasks, row, gateway_factory)
    return catalogue.describe(db, row, user, detail=True)


@router.get("/evaluations/{evaluation_id}")
def read_evaluation(evaluation_id: str, db: DB, user: Viewer, method: Optional[str] = Query(None, pattern="^(human|ai|script)$")):
    return catalogue.describe(db, catalogue.lookup(db, evaluation_id, user), user, detail=True, method=method)


@router.patch("/evaluations/{evaluation_id}")
def update_evaluation(evaluation_id: str, body: EvaluationPatch, db: DB, user: Actor, clock: Now, background_tasks: BackgroundTasks,
                      gateway_factory=Depends(get_model_gateway_lazily)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    before = row.source_details
    row = evaluations.patch(db, row, body, user, clock())
    if row.source_details != before:
        _refresh_source_keys(background_tasks, row, gateway_factory)
    return catalogue.describe(db, row, user, detail=True)


@router.post("/evaluations/{evaluation_id}/publish")
def publish_evaluation(evaluation_id: str, db: DB, user: Actor, clock: Now, background_tasks: BackgroundTasks,
        gateway_factory=Depends(get_model_gateway_lazily), source: SkillSource = Depends(get_skill_source), storage_factory=Depends(get_object_storage_lazily)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    try:
        gateway = provider_catalogue(db, user, gateway_factory()) if set(row.methods) & {"human", "ai"} else None
        row = evaluations.publish(db, row, user, clock(), gateway, source, storage_factory)
    except arena_model_pool.ModelsWithoutTools as exc:
        raise HTTPException(422, "These models cannot run a skill’s scripts: " + ", ".join(exc.model_ids)
                            + ". Choose models that support tools.") from None
    except (arena_model_pool.ModelNotOffered, ModelGatewayError) as exc:
        raise _provider_error(exc) from None
    except SKILL_ERRORS as exc:
        raise _skill_failed(exc) from None
    _translate_questions(background_tasks, db, row, gateway_factory, clock)
    return catalogue.describe(db, row, user, detail=True)


@router.post("/evaluations/{evaluation_id}/translate-questions", status_code=202)
def translate_questions(evaluation_id: str, db: DB, user: Actor, clock: Now, background_tasks: BackgroundTasks,
                        gateway_factory=Depends(get_model_gateway_lazily)):
    """Translate the questions still in one language only: those of an older
    challenge, and those whose translation failed."""
    row = catalogue.stored(db, catalogue.lookup(db, evaluation_id, user, manage=True))
    if studio_translation.into(row) is None:
        raise HTTPException(422, "Only human voting on Tibetan or English questions is kept in both languages.")
    if row.status != "published":
        raise HTTPException(409, "Questions are translated once the evaluation is published.")
    return {"translating": _translate_questions(background_tasks, db, row, gateway_factory, clock)}


@router.get("/evaluations/{evaluation_id}/leaderboard")
def leaderboard(evaluation_id: str, db: DB, user: Viewer, method: str = Query("human", pattern="^(human|ai|script)$"), run_id: Optional[str] = None):
    return catalogue.ranking(db, catalogue.lookup(db, evaluation_id, user), user, method, run_id=run_id)


@router.get("/evaluations/{evaluation_id}/download-link")
def download_link(evaluation_id: str, submission_id: uuid.UUID, db: DB, user: Viewer, storage: ObjectStorage = Depends(get_object_storage)):
    row = catalogue.lookup(db, evaluation_id, user)
    access.guard(db, row, user, results=True)
    access.guard(db, row, user, materials=True)
    submission = db.get(Submission, submission_id)
    if submission is None or submission.challenge_id != row.benchmark_id:
        raise HTTPException(404, "This evaluation has no such submission.")
    try:
        return {"url": presigned_download_url(db, storage, submission_id)}
    except DownloadNotFound:
        raise HTTPException(404, "No downloadable artifact exists for this submission.") from None


@router.get("/evaluations/{evaluation_id}/skill-download-link")
def skill_download_link(evaluation_id: str, db: DB, user: Viewer, storage: ObjectStorage = Depends(get_object_storage)):
    row = catalogue.lookup(db, evaluation_id, user)
    access.guard(db, row, user, results=True)
    access.guard(db, row, user, materials=True)
    arena = db.get(ArenaChallenge, row.arena_id) if row.arena_id else None
    key = ((arena.skill_source or {}) if arena else {}).get("snapshot_key")
    if not key:
        raise HTTPException(404, "This evaluation has no imported skill snapshot.")
    return {"url": storage.presigned_download_url(key, expires_in_seconds=300, file_name="evaluated-skill.zip")}


def _with_backgrounds(db, items):
    """Add ``background`` to each member row: the scholarly background they
    chose to share, or None."""
    shared = scholar.shared(db, [item["user_id"] for item in items])
    for item in items:
        item["background"] = shared.get(item["user_id"])
    return items


@router.get("/evaluations/{evaluation_id}/members")
def list_members(evaluation_id: str, db: DB, user: Actor, storage: ObjectStorage = Depends(get_object_storage)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    return {"items": _with_backgrounds(db, reviewer_photos.with_photos(db, evaluations.members(db, row), storage, user))}


@router.post("/evaluations/{evaluation_id}/members", status_code=201)
def add_member(evaluation_id: str, body: MemberAdd, db: DB, user: Actor, clock: Now,
               storage: ObjectStorage = Depends(get_object_storage)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    return {"items": _with_backgrounds(db, reviewer_photos.with_photos(db, evaluations.add_member(db, row, body, user, clock()), storage, user))}


# Declared before the member DELETE below, whose ``:path`` would otherwise
# also match ``.../photo``.
@router.post("/evaluations/{evaluation_id}/members/{user_id:path}/photo")
def set_member_photo(evaluation_id: str, user_id: str, db: DB, user: Actor, clock: Now, file: UploadFile = File(...),
                     storage: ObjectStorage = Depends(get_object_storage)):
    """Upload a photo for a reviewer of this evaluation (JPEG, PNG or WebP,
    at most 5 MB). It is shown wherever they are listed as a reviewer."""
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    content = file.file.read(reviewer_photos.MAX_PHOTO_BYTES + 1)
    return {"photo_url": reviewer_photos.set_photo(db, row, user_id, content, user, storage, clock())}


@router.delete("/evaluations/{evaluation_id}/members/{user_id:path}/photo", status_code=204)
def remove_member_photo(evaluation_id: str, user_id: str, db: DB, user: Actor,
                        storage: ObjectStorage = Depends(get_object_storage)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    reviewer_photos.remove_photo(db, row, user_id, user, storage)
    return Response(status_code=204)


@router.delete("/evaluations/{evaluation_id}/members/{user_id:path}", status_code=204)
def remove_member(evaluation_id: str, user_id: str, db: DB, user: Actor):
    evaluations.remove_member(db, catalogue.lookup(db, evaluation_id, user, manage=True), user_id)
    return Response(status_code=204)


@router.post("/evaluations/{evaluation_id}/benchmark", status_code=201)
def configure_benchmark(evaluation_id: str, db: DB, user: Actor, clock: Now,
        category_id: uuid.UUID = Form(...), scorer_name: str = Form(...), scorer_params: str = Form("{}"),
        inputs_file: UploadFile = File(...), ground_truth_file: UploadFile = File(...), media_archive_file: Optional[UploadFile] = File(None),
        storage: ObjectStorage = Depends(get_object_storage), max_media_bytes: int = Depends(media_archive_size_limit)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    row = evaluations.configure_benchmark(db, row, user, clock(), storage, category_id=category_id,
        scorer_name=scorer_name, scorer_params=scorer_params,
        inputs=inputs_file.file.read(10 * 1024 * 1024 + 1), ground_truth=ground_truth_file.file.read(10 * 1024 * 1024 + 1),
        media_archive=media_archive_file.file if media_archive_file else None, max_media_bytes=max_media_bytes)
    return catalogue.describe(db, row, user, detail=True)


@router.get("/evaluations/{evaluation_id}/contributions")
def contributions(evaluation_id: str, db: DB, user: Actor):
    row = catalogue.lookup(db, evaluation_id, user)
    query = db.query(CaseContribution).filter(CaseContribution.evaluation_id == row.id)
    if not access.manages(row, user):
        query = query.filter(CaseContribution.user_id == user.id)
    return {"items": [evaluations.contribution_read(item) for item in query.order_by(CaseContribution.created_at.desc())]}


@router.post("/evaluations/{evaluation_id}/contributions", status_code=201)
def contribute(evaluation_id: str, db: DB, user: Actor, clock: Now, file: Optional[UploadFile] = File(None), text: Optional[str] = Form(None), note: str = Form("", max_length=3000)):
    if (file is None) == (text is None):
        raise HTTPException(422, "Upload a file or paste test cases, not both.")
    row = catalogue.lookup(db, evaluation_id, user)
    content = file.file.read(evaluations.MAX_CONTRIBUTION_BYTES + 1) if file else text.encode()
    result = evaluations.contribute(db, row, content, file.filename if file else None, note, user, clock())
    return evaluations.contribution_read(result)


@router.post("/contributions/{contribution_id}/review")
def review_contribution(contribution_id: uuid.UUID, body: Review, db: DB, user: Actor, clock: Now, background_tasks: BackgroundTasks,
                        storage_factory=Depends(get_object_storage_lazily), gateway_factory=Depends(get_model_gateway_lazily)):
    row = db.get(CaseContribution, contribution_id)
    if row is None:
        raise HTTPException(404, "Contribution not found.")
    row = evaluations.review_contribution(db, row, body, user, clock(), storage_factory)
    if row.status == "accepted":
        _translate_questions(background_tasks, db, db.get(Evaluation, row.evaluation_id), gateway_factory, clock)
    return evaluations.contribution_read(row)


@router.get("/evaluations/{evaluation_id}/versions")
def versions(evaluation_id: str, db: DB, user: Actor):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    return {"items": [{"version": item.version, "case_count": len(item.cases), "created_at": item.created_at} for item in db.query(DatasetVersion).filter(DatasetVersion.evaluation_id == row.id).order_by(DatasetVersion.version.desc())]}


@router.get("/evaluations/{evaluation_id}/evidence")
def evaluation_evidence(evaluation_id: str, db: DB, user: Viewer, response: Response, clock: Now,
                        method: str = Query("ai", pattern="^(human|ai|script)$"),
                        run_id: Optional[str] = None, case_id: Optional[str] = Query(None, max_length=100),
                        q: Optional[str] = Query(None, max_length=300), topic: Optional[str] = Query(None, max_length=100),
                        limit: int = Query(25, ge=1, le=50), offset: int = Query(0, ge=0)):
    row = catalogue.lookup(db, evaluation_id, user)
    access.guard(db, row, user, results=True)
    full = user is not None and access.materials_visible(db, row, user)
    if full:
        evidence.limit_reads(user.id)
    sample = row.status == "published" and row.participant_access == "public" and row.result_visibility == "public"
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive, nosnippet"
    return evidence.read(db, row, method, run_id, case_id, q, topic, limit, offset,
                         full_access=full, sample_access=sample, manager=access.manages(row, user), now=clock(),
                         blind=access.grading_is_blind(row, user))


@router.get("/evaluations/{evaluation_id}/dataset")
def download_dataset(evaluation_id: str, db: DB, user: Viewer, version: Optional[int] = Query(None, ge=1)):
    row = catalogue.lookup(db, evaluation_id, user)
    if not access.manages(row, user):
        access.guard(db, row, user, participation=True)
    if user is None:
        raise HTTPException(401, "Sign in to download the complete benchmark.")
    evidence.limit_reads(user.id)
    item = evaluations.dataset(db, row, version)
    if item is None:
        raise HTTPException(404, "No accepted dataset version exists yet.")
    # Reference answers never leave through a participant download.
    content = "".join(json.dumps({"id": case["id"], "input": case["input"]}, ensure_ascii=False) + "\n" for case in item.cases)
    return Response(content, media_type="application/x-ndjson", headers={"Content-Disposition": f'attachment; filename="evaluation-inputs-v{item.version}.jsonl"', "Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow, noarchive, nosnippet"})


@router.post("/evaluations/{evaluation_id}/next-version", status_code=201)
def next_evaluation_version(evaluation_id: str, db: DB, user: Actor, clock: Now, storage_factory=Depends(get_object_storage_lazily)):
    original = catalogue.lookup(db, evaluation_id, user, manage=True)
    row = evaluations.next_version(db, original, user, clock(), storage_factory)
    return catalogue.describe(db, row, user, detail=True)


@router.post("/evaluations/{evaluation_id}/runs", status_code=202)
def queue_run(evaluation_id: str, body: AiRunCreate, db: DB, user: Actor, clock: Now, gateway: ModelGateway = Depends(get_model_gateway)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    try:
        run = ai.queue(db, row, body, user, clock(), provider_catalogue(db, user, gateway))
    except (arena_model_pool.ModelNotOffered, ModelGatewayError) as exc:
        raise _provider_error(exc) from None
    return ai.read_run(db, run)


@router.post("/evaluations/{evaluation_id}/run-estimate")
def estimate_run(evaluation_id: str, body: AiRunCreate, db: DB, user: Actor, gateway: ModelGateway = Depends(get_model_gateway)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    try:
        return ai.estimate(db, row, body, user, provider_catalogue(db, user, gateway))
    except (arena_model_pool.ModelNotOffered, ModelGatewayError) as exc:
        raise _provider_error(exc) from None


@router.get("/evaluations/{evaluation_id}/reusable-runs")
def reusable_runs(evaluation_id: str, db: DB, user: Actor):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    return ai.reusable_runs(db, row, user)


@router.get("/evaluations/{evaluation_id}/runs")
def runs(evaluation_id: str, db: DB, user: Viewer):
    row = catalogue.lookup(db, evaluation_id, user)
    access.guard(db, row, user, results=True)
    items = db.query(AiRun).filter(AiRun.evaluation_id == row.id).order_by(AiRun.created_at.desc()).limit(100)
    can_read_materials = user is not None and access.materials_visible(db, row, user)
    results = [ai.read_run(db, run) for run in items]
    if not can_read_materials:
        for item in results:
            item.update(rubric=None, details_withheld=True)
    return {"items": results}


@router.get("/runs/{run_id}")
def run_detail(run_id: uuid.UUID, db: DB, user: Viewer):
    run = db.get(AiRun, run_id)
    if run is None:
        raise HTTPException(404, "AI run not found.")
    row = catalogue.lookup(db, str(run.evaluation_id), user)
    access.guard(db, row, user, results=True)
    can_read_materials = user is not None and access.materials_visible(db, row, user) and not access.grading_is_blind(row, user)
    if can_read_materials:
        evidence.limit_reads(user.id)
    result = ai.read_run(db, run, detail=can_read_materials)
    result["details_withheld"] = not can_read_materials
    if not can_read_materials:
        result.update(rubric=None, comparisons=[])
    elif row.paper_id and run.reference_mode == "reference" and not access.manages(row, user):
        # A judge that had the correct answer can repeat it in its reasons.
        for comparison in result["comparisons"]:
            comparison["judgements"] = [{"judge_model_id": item.get("judge_model_id"), "verdict": item.get("verdict"), "reason": None}
                                        for item in comparison["judgements"] or []]
    return result


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: uuid.UUID, db: DB, user: Actor, clock: Now):
    run = db.get(AiRun, run_id, with_for_update=True)
    if run is None:
        raise HTTPException(404, "AI run not found.")
    catalogue.lookup(db, str(run.evaluation_id), user, manage=True)
    if run.status not in ("queued", "running"):
        raise HTTPException(409, "This run has already finished.")
    run.cancel_requested = True
    if run.status == "queued":
        run.status, run.completed_at = "cancelled", clock()
    db.commit()
    return ai.read_run(db, run)


@router.get("/resources")
def resources(db: DB, category: Optional[str] = None, q: Optional[str] = Query(None, max_length=300), language: Optional[str] = None, tag: Optional[str] = None):
    return community.resources(db, category, q, language, tag)


@router.post("/resources", status_code=201)
def publish_resource(body: ResourceWrite, db: DB, admin: Admin, clock: Now):
    return community.publish(db, body, admin, clock())


@router.get("/resources/manage")
def managed_resources(db: DB, admin: Admin):
    """Listed and archived entries with who last changed them, for admins."""
    return community.managed(db)


@router.put("/resources/{resource_id}")
def edit_resource(resource_id: str, body: ResourceWrite, db: DB, admin: Admin, clock: Now):
    return community.edit(db, community.lookup(db, resource_id), body, admin, clock())


@router.patch("/resources/{resource_id}")
def set_resource_status(resource_id: str, body: ResourceStatus, db: DB, admin: Admin, clock: Now):
    return community.set_status(db, community.lookup(db, resource_id), body.status, admin, clock())


@router.get("/resources/suggestions")
def suggestions(db: DB, user: Actor, mine: bool = True):
    query = db.query(ResourceSuggestion).filter(ResourceSuggestion.source.is_(None))
    if mine or user.role != ADMIN_ROLE:
        query = query.filter(ResourceSuggestion.user_id == user.id)
    return {"items": [community.resource_read(row, review=True, db=db) for row in query.order_by(ResourceSuggestion.created_at.desc()).limit(200)]}


@router.post("/resources/suggestions", status_code=201)
def suggest_resource(body: ResourceCreate, db: DB, user: Actor, clock: Now):
    return community.suggest(db, body, user, clock())


@router.patch("/resources/suggestions/{suggestion_id}")
def review_resource(suggestion_id: uuid.UUID, body: Review, db: DB, admin: Admin, clock: Now):
    row = db.get(ResourceSuggestion, suggestion_id)
    if row is None:
        raise HTTPException(404, "Suggestion not found.")
    return community.review_resource(db, row, body, admin, clock())


@router.get("/support")
def support(db: DB, clock: Now):
    from service import platform_forms as forms
    return {**community.support(db, clock()), "donation_url": forms.donation_url(), "supporters": forms.supporters(db)}


@router.post("/support/pledges", status_code=201)
def pledge(body: PledgeCreate, db: DB, user: Actor, clock: Now):
    return community.pledge(db, body, user, clock())


@router.put("/support/budget")
def update_budget(body: BudgetUpdate, db: DB, admin: Admin, clock: Now):
    return community.record_budget(db, body, admin, clock())


@router.get("/packages")
def package_versions(db: DB, user: Actor):
    from models.configuration import PackageVersion as Version
    from service import packages
    rows = db.query(Version).filter(packages.visible(user)).order_by(Version.created_at.desc()).all()
    names = packages.owners(db, rows)
    return [packages.describe(p, user, names.get(p.owner_id)) for p in rows]


def _load_skill(file: Optional[UploadFile], github: Optional[str], source: SkillSource):
    """One skill from a ZIP or a GitHub folder, checked but not yet saved."""
    from service import packages
    if file:
        data = file.file.read(arena_skills.MAX_ZIP_BYTES + 1)
        if len(data) > arena_skills.MAX_ZIP_BYTES:
            raise HTTPException(413, "ZIP exceeds 10 MiB.")
        return packages.load_zip(data)
    from ports.skill_source import GitHubSkillSource
    if isinstance(source, GitHubSkillSource):
        source = GitHubSkillSource()  # Never lend the platform token to an importer.
    return arena_skills.load_from_link(source, arena_skills.parse_link(github))


@router.post("/packages", status_code=201)
def upload_package(db: DB, user: Actor, clock: Now, name: str = Form(...),
                   file: Optional[UploadFile] = File(None), github: Optional[str] = Form(None),
                   share_consent: bool = Form(False), storage: ObjectStorage = Depends(get_object_storage),
                   source: SkillSource = Depends(get_skill_source)):
    from service import packages
    if bool(file) == bool(github):
        raise HTTPException(422, "Choose one ZIP or GitHub folder.")
    try:
        return packages.create(db, storage, _load_skill(file, github, source), name, share_consent, user, clock())
    except SKILL_ERRORS as exc:
        raise _skill_failed(exc) from None


MAX_ADMIN_SKILLS = 20


@router.get("/admin/packages")
def official_packages(db: DB, admin: Admin):
    """Every official skill, hidden or shown, with how many evaluations use it."""
    from models.configuration import PackageVersion as Version
    from service import packages
    rows = db.query(Version).filter(Version.official).order_by(Version.created_at.desc()).all()
    names = packages.owners(db, rows)
    return [{**packages.describe(p, admin, names.get(p.owner_id)), "used_in": packages.usage(db, p)} for p in rows]


@router.post("/admin/packages")
def upload_official_packages(db: DB, admin: Admin, clock: Now,
                             files: list[UploadFile] = File(default=[]), names: list[str] = Form(default=[]),
                             github: Optional[str] = Form(None), github_name: Optional[str] = Form(None),
                             shared: bool = Form(True), collection_id: Optional[str] = Form(None), storage: ObjectStorage = Depends(get_object_storage),
                             source: SkillSource = Depends(get_skill_source)):
    """Official skills, one per ZIP (named by ``names`` in order) and one for
    a GitHub folder. Each is saved or refused on its own, so one bad file
    never stops the rest. All go into ``collection_id``, when given."""
    from service import packages, skill_collections
    if collection_id:
        skill_collections.get(db, collection_id)
    jobs = [(name, file, None) for file, name in zip(files, names)]
    if github:
        jobs.append((github_name or "", None, github))
    if not jobs or len(files) != len(names):
        raise HTTPException(422, "Choose ZIP files with a name for each, or a GitHub folder.")
    if len(jobs) > MAX_ADMIN_SKILLS:
        raise HTTPException(422, f"Upload at most {MAX_ADMIN_SKILLS} skills at a time.")
    created, failed = [], []
    for name, file, link in jobs:
        try:
            pkg = packages.create(db, storage, _load_skill(file, link, source), name, shared, admin, clock(), official=True,
                                  collection_id=collection_id or None)
            created.append({**pkg, "used_in": 0})
        except SKILL_ERRORS as exc:
            failed.append({"name": name, "error": _skill_failed(exc).detail})
        except HTTPException as exc:
            failed.append({"name": name, "error": exc.detail})
    return {"created": created, "failed": failed}


class OfficialChange(BaseModel):
    """What to change; a field left out stays as it is."""
    shared: bool = True
    # Null takes the skill out of its collection.
    collection_id: Optional[str] = None


@router.patch("/admin/packages/{identifier}")
def change_official_package(identifier: str, body: OfficialChange, db: DB, admin: Admin):
    from service import packages
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Give shared or collection_id.")
    return {**packages.update_official(db, identifier, changes, admin), "used_in": packages.usage(db, packages.allowed(db, identifier, admin))}


class CollectionNames(BaseModel):
    """The name of a collection in one or more UI languages."""
    names: dict


@router.get("/admin/skill-collections")
def skill_collection_list(db: DB, _admin: Admin):
    """Every collection of official skills, empty ones included."""
    from service import skill_collections
    return [skill_collections.describe(c) for c in skill_collections.everything(db)]


@router.post("/admin/skill-collections", status_code=201)
def skill_collection_create(body: CollectionNames, db: DB, admin: Admin, clock: Now):
    from service import skill_collections
    return skill_collections.create(db, body.names, admin, clock())


@router.patch("/admin/skill-collections/{identifier}")
def skill_collection_rename(identifier: str, body: CollectionNames, db: DB, _admin: Admin, clock: Now):
    from service import skill_collections
    return skill_collections.rename(db, identifier, body.names, clock())


@router.delete("/admin/skill-collections/{identifier}", status_code=204)
def skill_collection_delete(identifier: str, db: DB, _admin: Admin):
    """Delete a collection. Its skills stay, in no collection."""
    from service import skill_collections
    skill_collections.delete(db, identifier)
    return Response(status_code=204)


@router.get("/packages/{identifier}/download")
def download_package(identifier: str, db: DB, user: Actor, storage: ObjectStorage = Depends(get_object_storage)):
    from service import packages
    pkg = packages.allowed(db, identifier, user)
    return Response(packages.snapshot(storage, pkg), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{pkg.id}.zip"', "Cache-Control": "private, no-store"})


@router.delete("/packages/{identifier}", status_code=204)
def delete_package(identifier: str, db: DB, user: Actor, storage: ObjectStorage = Depends(get_object_storage)):
    from service import packages
    packages.delete(db, storage, identifier, user)
    return Response(status_code=204)


@router.get("/harnesses")
def available_harnesses(user: Actor):
    from service.configurations import available
    return available(user)


from service import predictions


@router.get("/evaluations/{evaluation_id}/predictions")
def prediction_list(evaluation_id: str, db: DB, user: Actor):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    jobs = db.query(predictions.PredictionJob).filter_by(evaluation_id=row.id, created_by=user.id).filter(
        predictions.PredictionJob.settings["kind"].as_string().is_(None))  # not question translations
    return [predictions.describe(job) for job in jobs.order_by(predictions.PredictionJob.created_at.desc()).limit(25)]


@router.post("/evaluations/{evaluation_id}/predictions", status_code=202)
def generate_predictions(evaluation_id: str, body: predictions.Generate, db: DB, user: Actor,
                         clock: Now, gateway: ModelGateway = Depends(get_model_gateway)):
    row = catalogue.lookup(db, evaluation_id, user, manage=True)
    try:
        return predictions.enqueue(db, user, row, body, provider_catalogue(db, user, gateway), clock())
    except (arena_model_pool.ModelNotOffered, ModelGatewayError) as exc:
        raise _provider_error(exc) from None
