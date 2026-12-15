"""``/arena/challenges``: the Zero-shot Arena's Arena Challenges."""

import uuid
from typing import Annotated, Callable, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, UploadFile, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy.orm import Session

from auth import get_optional_user, require_signed_in_admin
from database import get_db
from models.user import User
from models.arena_challenge import ArenaChallenge
from ports.clock import Clock, get_clock
from ports.model_gateway import (
    COMPLETION_TIMEOUT_SECONDS,
    ModelGateway,
    ModelGatewayError,
    ModelGatewayTimeout,
    get_model_gateway,
)
from ports.object_storage import ObjectStorage, get_object_storage_lazily
from ports.sandbox import RUNNABLE_EXTENSIONS, Sandbox, SandboxNotConfigured, get_sandbox_lazily
from routers.arena_models import gateway_failed
from schemas.arena_challenges import (
    ArenaChallengeAccessChange,
    ArenaChallengeCreate,
    ArenaChallengeFromSkill,
    ArenaChallengeRead,
    ArenaChallengeRename,
    SkillPreviewRead,
    TryPrompt,
    TryPromptRead,
)
from service import arena_challenges, arena_evaluators, arena_model_pool, arena_skills, script_tool
from service import platform_access

router = APIRouter(prefix="/arena/challenges", tags=["arena challenges"])

db_dependency = Annotated[Session, Depends(get_db)]
NOT_ADMIN = {403: {"description": "The signed-in user is not an admin."}}
NOT_FOUND = {404: {"description": "No Arena Challenge has this id."}}


def arena_challenge_or_404(
    db: db_dependency,
    arena_challenge_id: uuid.UUID = Path(..., description="The Arena Challenge's id"),
    user: Optional[User] = Depends(get_optional_user),
) -> ArenaChallenge:
    arena_challenge = arena_challenges.get(db, arena_challenge_id)
    if arena_challenge is None:
        raise arena_challenges.ArenaChallengeNotFound()
    platform_access.guard_arena(db, arena_challenge_id, user)
    return arena_challenge


@router.get("", response_model=List[ArenaChallengeRead], summary="List the Live and Closed Arena Challenges")
def list_arena_challenges(db: db_dependency, user: Optional[User] = Depends(get_optional_user)):
    """Public: no sign-in needed. Newest first. Every Arena Challenge is
    listed, so its Arena Leaderboard stays public; ``can_battle`` says
    whether the user asking may start Battles in it (false in an
    ``evaluators`` one unless they are one of its Arena Evaluators or an
    admin)."""
    evaluator_of = arena_evaluators.evaluating(db, user)
    result = []
    for arena_challenge in arena_challenges.list_all(db):
        evaluation = platform_access.for_arena(db, arena_challenge.id)
        if evaluation is not None and not platform_access.visible(db, evaluation, user):
            continue
        changes = {"can_battle": arena_evaluators.may_battle_in(arena_challenge, user, evaluator_of)}
        if evaluation is not None:
            changes["can_battle"] = "human" in evaluation.methods and platform_access.participates(db, evaluation, user)
            if not platform_access.results_visible(db, evaluation, user):
                changes["battle_count"] = 0
            if not platform_access.materials_visible(db, evaluation, user):
                changes.update(prompt="", skill=None)
        result.append(ArenaChallengeRead.model_validate(arena_challenge).model_copy(update=changes))
    return result


SKILL_REFUSALS = {400: {"description": "Not a skill zip Arena can use (the detail says why)."}}
CREATE_REFUSALS = {
    502: {"description": "An inference provider failed."},
    422: {"description": "A field is missing, empty or unknown, or fewer than two different starting models."},
}

SkillFile = Annotated[
    UploadFile,
    File(description="The skill as a .zip: SKILL.md and its files, at the top or inside one folder"),
]


def _uploaded_skill(skill_file: UploadFile) -> arena_skills.ImportedSkill:
    """The skill in the uploaded zip; 400 says why it cannot be used."""
    # One byte more than allowed is enough to see that a zip is too big.
    data = skill_file.file.read(arena_skills.MAX_ZIP_BYTES + 1)
    try:
        return arena_skills.load_from_zip(data, skill_file.filename or "")
    except arena_skills.InvalidSkill as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post(
    "/skill-preview",
    response_model=SkillPreviewRead,
    summary="Read an uploaded skill and show the Arena Prompt it would make (admin)",
    responses={**NOT_ADMIN, **SKILL_REFUSALS},
)
def preview_skill(skill_file: SkillFile, admin: User = Depends(require_signed_in_admin)):
    """Nothing is stored: send the same zip to ``/arena/challenges/from-skill``
    to create the Arena Challenge."""
    skill = _uploaded_skill(skill_file)
    return SkillPreviewRead(
        **skill.origin.record(),
        name=skill.name,
        description=skill.description,
        license=skill.license,
        prompt=skill.prompt,
        files=[file.__dict__ for file in skill.files],
        runnable_scripts=script_tool.runnable_scripts(skill.contents),
    )


def _create(*args, **kwargs) -> ArenaChallenge:
    """``arena_challenges.create``, with its refusals as HTTP answers."""
    try:
        return arena_challenges.create(*args, **kwargs)
    except arena_model_pool.ModelNotOffered as exc:
        raise HTTPException(
            status_code=400,
            detail="No inference provider lists "
            + ", ".join(exc.model_ids)
            + " as a text model that can join an Arena Model Pool.",
        ) from None
    except arena_model_pool.ModelsWithoutTools as exc:
        raise HTTPException(
            status_code=400,
            detail="To run the skill's scripts a model must support tools; these do not: "
            + ", ".join(exc.model_ids)
            + ".",
        ) from None
    except arena_challenges.NoRunnableScripts:
        raise HTTPException(
            status_code=400,
            detail=f"The skill has no script models can run ({', '.join(RUNNABLE_EXTENSIONS)}).",
        ) from None
    except ModelGatewayError as exc:
        raise gateway_failed(exc) from None


@router.post(
    "",
    response_model=ArenaChallengeRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create an Arena Challenge, Live at once, with its starting Arena Model Pool (admin)",
    responses={
        **NOT_ADMIN,
        **CREATE_REFUSALS,
        400: {
            "description": "No inference provider lists a starting model as a text model that is not :free."
        },
        503: {"description": "No inference provider is configured."},
    },
)
def create_arena_challenge(
    fields: ArenaChallengeCreate,
    db: db_dependency,
    admin: User = Depends(require_signed_in_admin),
    gateway: ModelGateway = Depends(get_model_gateway),
    clock: Clock = Depends(get_clock),
):
    """The languages and the Arena Prompt can never be changed afterwards.
    The starting models become its Arena Model Pool; nothing is stored if
    no inference provider offers any one of them."""
    return _create(db, gateway, fields, admin, clock())


def _skill_fields(
    fields: str = Form(..., description="The Arena Challenge's other fields: an ``ArenaChallengeFromSkill``, as JSON"),
) -> ArenaChallengeFromSkill:
    """The JSON part of the multipart form; 422 as for a JSON body."""
    try:
        return ArenaChallengeFromSkill.model_validate_json(fields)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        raise RequestValidationError(
            [{**error, "loc": ("body", "fields", *error["loc"])} for error in errors]
        ) from None


@router.post(
    "/from-skill",
    response_model=ArenaChallengeRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create an Arena Challenge from an uploaded skill, Live at once (admin)",
    responses={
        **NOT_ADMIN,
        **CREATE_REFUSALS,
        400: {
            "description": "The skill zip cannot be used, or no inference provider lists a starting model. With "
            "`scripts_enabled`: the skill has no script that can run, or a starting model cannot call tools."
        },
        503: {
            "description": "No inference provider is configured, or `scripts_enabled` and no script runner is."
        },
    },
)
def create_arena_challenge_from_skill(
    skill_file: SkillFile,
    db: db_dependency,
    admin: User = Depends(require_signed_in_admin),
    fields: ArenaChallengeFromSkill = Depends(_skill_fields),
    gateway: ModelGateway = Depends(get_model_gateway),
    clock: Clock = Depends(get_clock),
    storage: Callable[[], ObjectStorage] = Depends(get_object_storage_lazily),
    sandbox: Callable[[], Sandbox] = Depends(get_sandbox_lazily),
):
    """As creating one with a written prompt, but the prompt the skill makes
    becomes the Arena Prompt, and the zip is stored privately as it is, with
    a snapshot of the files used. ``scripts_enabled`` lets the models of its Battles run the
    skill's scripts; that is fixed as well."""
    if fields.scripts_enabled:
        try:
            sandbox()
        except SandboxNotConfigured as exc:
            raise HTTPException(
                status_code=503, detail=f"Models cannot run scripts: no script runner is configured ({exc})."
            ) from None
    skill = _uploaded_skill(skill_file)
    return _create(db, gateway, fields, admin, clock(), skill=skill, storage=storage())


@router.post(
    "/try-prompt",
    response_model=TryPromptRead,
    summary="Run a draft Arena Prompt on one Arena Model with sample text (admin)",
    responses={
        **NOT_ADMIN,
        502: {"description": "The model call failed."},
        503: {"description": "No inference provider is configured."},
        504: {"description": "The model did not answer in time."},
    },
)
def try_arena_prompt(
    attempt: TryPrompt,
    admin: User = Depends(require_signed_in_admin),
    gateway: ModelGateway = Depends(get_model_gateway),
):
    """The model's output and usage (tokens and cost). Nothing is stored, it
    counts toward no limit and no Rating moves."""
    try:
        completion = arena_challenges.try_prompt(gateway, attempt.model_id, attempt.prompt, attempt.text)
    except ModelGatewayTimeout:
        raise HTTPException(
            status_code=504, detail=f"The model did not answer within {COMPLETION_TIMEOUT_SECONDS} seconds."
        ) from None
    except ModelGatewayError as exc:
        raise HTTPException(status_code=502, detail=f"The model call failed: {exc}") from None
    return TryPromptRead.from_completion(completion)


@router.patch(
    "/{arena_challenge_id}",
    response_model=ArenaChallengeRead,
    summary="Rename an Arena Challenge or change its card description (admin)",
    responses={
        **NOT_ADMIN,
        **NOT_FOUND,
        422: {"description": "Neither a name nor a description, or another field, was sent."},
    },
)
def rename_arena_challenge(
    change: ArenaChallengeRename,
    db: db_dependency,
    admin: User = Depends(require_signed_in_admin),
    arena_challenge: ArenaChallenge = Depends(arena_challenge_or_404),
):
    """Only the name and the description change. The Arena Prompt, the
    languages and the status are refused (ADR 0002); Close has its own
    route."""
    return arena_challenges.rename(db, arena_challenge, change.name, change.description)


@router.put(
    "/{arena_challenge_id}/access",
    response_model=ArenaChallengeRead,
    summary="Open an Arena Challenge to anyone signed in, or restrict it to its Arena Evaluators (admin)",
    responses={**NOT_ADMIN, **NOT_FOUND, 409: {"description": "It is Closed."}},
)
def change_arena_challenge_access(
    change: ArenaChallengeAccessChange,
    db: db_dependency,
    admin: User = Depends(require_signed_in_admin),
    arena_challenge: ArenaChallenge = Depends(arena_challenge_or_404),
):
    """``evaluators``: only its Arena Evaluators and admins may start new
    Battles. ``open``: anyone signed in may. The list of evaluators is kept
    either way, and Votes already cast keep counting."""
    try:
        return arena_evaluators.set_access(db, arena_challenge, change.access)
    except arena_evaluators.EvaluatorsOfClosedArenaChallenge:
        raise HTTPException(
            status_code=409, detail="This Arena Challenge is Closed, so who can battle in it cannot change."
        ) from None


@router.post(
    "/{arena_challenge_id}/close",
    response_model=ArenaChallengeRead,
    summary="Close an Arena Challenge for good (admin)",
    responses={**NOT_ADMIN, **NOT_FOUND, 409: {"description": "It is Closed already."}},
)
def close_arena_challenge(
    db: db_dependency,
    admin: User = Depends(require_signed_in_admin),
    arena_challenge: ArenaChallenge = Depends(arena_challenge_or_404),
    clock: Clock = Depends(get_clock),
):
    """A Closed Arena Challenge accepts no new Battles and keeps its Arena
    Leaderboard. Closing is final: there is no way to reopen it."""
    try:
        return arena_challenges.close(db, arena_challenge, clock())
    except arena_challenges.AlreadyClosed:
        raise HTTPException(status_code=409, detail="This Arena Challenge is Closed already.")


@router.delete(
    "/{arena_challenge_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an Arena Challenge that has no Battles (admin)",
    responses={**NOT_ADMIN, **NOT_FOUND, 409: {"description": "It has Battles; Close it instead."}},
)
def delete_arena_challenge(
    db: db_dependency,
    admin: User = Depends(require_signed_in_admin),
    arena_challenge: ArenaChallenge = Depends(arena_challenge_or_404),
    storage: Callable[[], ObjectStorage] = Depends(get_object_storage_lazily),
):
    """Only while it has no Battles, so Votes and Ratings never vanish. An
    imported skill's snapshot goes with it."""
    try:
        arena_challenges.delete(db, arena_challenge, storage if arena_challenge.skill_source else None)
    except arena_challenges.HasBattles:
        raise HTTPException(
            status_code=409,
            detail="This Arena Challenge has Battles and cannot be deleted. Close it instead.",
        )
