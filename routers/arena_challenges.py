"""``/arena/challenges``: the Zero-shot Arena's Arena Challenges."""

import uuid
from typing import Annotated, Callable, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, status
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
from ports.skill_source import SkillSource, SkillSourceError, SkillSourceNotFound, get_skill_source
from routers.arena_models import gateway_failed
from schemas.arena_challenges import (
    ArenaChallengeAccessChange,
    ArenaChallengeCreate,
    ArenaChallengeRead,
    ArenaChallengeRename,
    SkillPreviewRead,
    SkillPreviewRequest,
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


SKILL_REFUSALS = {
    400: {"description": "Not a GitHub link to a skill, or a folder Arena cannot import (the detail says why)."},
    404: {"description": "GitHub has no such repo, branch, tag or commit, or it is private."},
    502: {"description": "GitHub could not be read."},
}


def _skill_failed(exc: Exception) -> HTTPException:
    """The answer to a skill that could not be imported."""
    if isinstance(exc, (arena_skills.InvalidSkillLink, arena_skills.InvalidSkill)):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, SkillSourceNotFound):
        return HTTPException(
            status_code=404,
            detail="GitHub has no repo, branch or folder at this link, or the repo is private.",
        )
    return HTTPException(status_code=502, detail=f"GitHub could not be read: {exc}")


SKILL_ERRORS = (arena_skills.InvalidSkillLink, arena_skills.InvalidSkill, SkillSourceError)


@router.post(
    "/skill-preview",
    response_model=SkillPreviewRead,
    summary="Read a skill on GitHub and show the Arena Prompt it would make (admin)",
    responses={**NOT_ADMIN, **SKILL_REFUSALS},
)
def preview_skill(
    request: SkillPreviewRequest,
    admin: User = Depends(require_signed_in_admin),
    source: SkillSource = Depends(get_skill_source),
):
    """Reads the linked folder at the commit its branch or tag points to now
    and pins that commit. Nothing is stored: send the returned ``pin`` as
    ``skill`` to create the Arena Challenge, which reads the same commit."""
    try:
        skill = arena_skills.load_from_link(source, arena_skills.parse_link(request.url))
    except SKILL_ERRORS as exc:
        raise _skill_failed(exc) from None
    return SkillPreviewRead(
        pin=skill.pin.__dict__,
        url=skill.url,
        name=skill.name,
        description=skill.description,
        license=skill.license,
        prompt=skill.prompt,
        files=[file.__dict__ for file in skill.files],
        runnable_scripts=script_tool.runnable_scripts(skill.contents),
    )


@router.post(
    "",
    response_model=ArenaChallengeRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create an Arena Challenge, Live at once, with its starting Arena Model Pool (admin)",
    responses={
        **NOT_ADMIN,
        400: {
            "description": "No inference provider lists a starting model as a text model that is not :free, "
            "or the skill cannot be imported. With `scripts_enabled`: the skill has no script that can "
            "run, or a starting model cannot call tools."
        },
        404: {"description": "The skill's repo or commit is not on GitHub (any more)."},
        422: {
            "description": "A field is missing or empty, fewer than two different starting models, or both "
            "or neither of a prompt and a skill, or `scripts_enabled` without a skill."
        },
        502: {"description": "An inference provider, or GitHub, failed."},
        503: {
            "description": "No inference provider is configured, or `scripts_enabled` and no script runner is."
        },
    },
)
def create_arena_challenge(
    fields: ArenaChallengeCreate,
    db: db_dependency,
    admin: User = Depends(require_signed_in_admin),
    gateway: ModelGateway = Depends(get_model_gateway),
    clock: Clock = Depends(get_clock),
    source: SkillSource = Depends(get_skill_source),
    storage: Callable[[], ObjectStorage] = Depends(get_object_storage_lazily),
    sandbox: Callable[[], Sandbox] = Depends(get_sandbox_lazily),
):
    """The languages and the Arena Prompt can never be changed afterwards.
    The starting models become its Arena Model Pool; nothing is stored if
    no inference provider offers any one of them.

    With ``skill`` instead of ``prompt``, the skill is read again at its
    pinned commit: the prompt it makes becomes the Arena Prompt, and a
    snapshot of its files is stored privately. ``scripts_enabled`` lets the
    models of its Battles run the skill's scripts; that is fixed as well."""
    if fields.scripts_enabled:
        try:
            sandbox()
        except SandboxNotConfigured as exc:
            raise HTTPException(
                status_code=503, detail=f"Models cannot run scripts: no script runner is configured ({exc})."
            ) from None
    skill = None
    if fields.skill is not None:
        try:
            skill = arena_skills.load_pinned(source, arena_skills.SkillPin(**fields.skill.model_dump()))
        except SKILL_ERRORS as exc:
            raise _skill_failed(exc) from None
    try:
        return arena_challenges.create(
            db, gateway, fields, admin, clock(), skill=skill, storage=storage() if skill is not None else None
        )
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
