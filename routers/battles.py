"""``/arena/battles``: the Zero-shot Arena's Battles.

Everything here needs a signed-in user (401 otherwise). A Battle is read
through ``schemas.battles.battle_read``, which hides the models from its
starter until the Battle is voted on. Battle ids use the ``uuid`` path
converter, so fixed paths such as ``/open`` or ``/quota`` never match
``/{battle_id}``.
"""

import uuid
from typing import Annotated, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from auth import get_optional_user
from battle_worker import BattleQueue, BattleTask, get_battle_queue
from database import get_db
from models.battle import Battle, BattleStatus
from models.user import User
from ports.clock import Clock, get_clock
from ports.model_gateway import ModelGateway, get_model_gateway
from schemas.battles import (
    BattleAdminRead,
    BattleQuotaRead,
    BattleRead,
    BattleSkip,
    BattleStart,
    BattleStarted,
    BattleVote,
    battle_read,
    starter_read,
    utc_timestamp,
)
from schemas.response_notes import ResponseNoteCreate, ResponseNoteRead, ResponseNoteUpdate, note_read
from service import battles, platform_access, response_notes
from service.arena_limits import arena_daily_battle_limit

router = APIRouter(prefix="/arena/battles", tags=["arena battles"])

db_dependency = Annotated[Session, Depends(get_db)]
BATTLE_NOT_FOUND = "Battle not found"
NOT_SIGNED_IN = {401: {"description": "Not signed in."}}
NOT_FOUND = {404: {"description": "No Battle has this id, or it is someone else's."}}


def require_signed_in_user(user: Optional[User] = Depends(get_optional_user)) -> User:
    """The signed-in user, or 401 without a token."""
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Sign in to battle.")
    return user


user_dependency = Annotated[User, Depends(require_signed_in_user)]


def _readable_battle_or_404(
    db: db_dependency,
    user: user_dependency,
    battle_id: uuid.UUID = Path(..., description="The Battle's id"),
) -> Battle:
    """The Battle, for its starter or an admin; 404 for anyone else, so
    other people's Battles are not even known to exist."""
    battle = battles.get(db, battle_id)
    if battle is None or not battles.can_read(battle, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=BATTLE_NOT_FOUND)
    return battle


def _read(db: Session, battle: Battle, user: User):
    """``battle`` for ``user``. Where people grade the AI judge's saved
    answers, the same answer comes back in other pairs, so its AI is named to
    those who manage the test only, until the test is closed."""
    evaluation = platform_access.for_arena(db, battle.arena_challenge_id)
    hidden = evaluation is not None and platform_access.grading_is_blind(evaluation, user)
    return battle_read(battle, user, names_hidden=hidden)


def _refusal(exc: Exception) -> HTTPException:
    """The answer to a refused start that carries only a detail."""
    if isinstance(exc, battles.ArenaChallengeClosed):
        return HTTPException(
            status.HTTP_409_CONFLICT, detail="This Arena Challenge is Closed and accepts no new Battles."
        )
    if isinstance(exc, battles.NotAnArenaEvaluator):
        return HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="This Arena Challenge is for its Arena Evaluators only. Ask an admin to add you.",
        )
    if isinstance(exc, battles.InvalidInputText):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if isinstance(exc, battles.NotEnoughArenaModels):
        return HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This Arena Challenge needs at least two Arena Models in its Arena Model Pool to start a Battle.",
        )
    raise TypeError(f"not a start refusal: {exc!r}")


def _checked_start(start: BattleStart, db: db_dependency, user: user_dependency) -> BattleStart:
    """The start request once its Arena Challenge and input text pass. It
    is resolved before the model gateway, so 401, 404, 409 and 400 come
    before a 503 for a missing inference provider key, in the spec's order.
    403 (not one of an ``evaluators`` Arena Challenge's Arena Evaluators)
    comes right after 409 for a Closed one."""
    try:
        battles.check_start(db, user, start.arena_challenge_id, start.input_text)
    except (battles.ArenaChallengeClosed, battles.NotAnArenaEvaluator, battles.InvalidInputText) as exc:
        raise _refusal(exc) from None
    return start


@router.post(
    "",
    response_model=BattleStarted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a Battle",
    responses={
        **NOT_SIGNED_IN,
        400: {
            "description": "The input text is missing, empty or longer than 2,000 characters, or was given in "
            "an Arena Challenge with Arena Questions."
        },
        403: {
            "description": "The Arena Challenge's access is 'evaluators' and the user is not one of its Arena "
            "Evaluators (admins always may)."
        },
        404: {"description": "No Arena Challenge has this id."},
        409: {
            "description": "The Arena Challenge is Closed, its questions are still being translated, or the "
            "user has an Open Battle; then the body also carries its `battle_id`."
        },
        429: {
            "description": "The user has reached the Daily Battle Limit; the body also carries `limit`, "
            "`used` and `resets_at` (the next 00:00 UTC)."
        },
        503: {
            "description": "No inference provider is configured, or the Arena Challenge's Arena Model Pool has fewer "
            "than two Arena Models."
        },
    },
)
def start_battle(
    start: Annotated[BattleStart, Depends(_checked_start)],
    db: db_dependency,
    user: user_dependency,
    _gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    battle_queue: Annotated[BattleQueue, Depends(get_battle_queue)],
    clock: Annotated[Clock, Depends(get_clock)],
    daily_battle_limit: Annotated[int, Depends(arena_daily_battle_limit)],
):
    """Draws two different Arena Models from the Arena Challenge's Arena
    Model Pool as Model A and Model B (at random; in an Arena Challenge with
    Arena Questions, the pair that has met least, given the question this
    user has had least), stores the Battle ``generating`` and queues it. Generation goes on without this request; poll the Battle
    until it is ``ready``."""
    now = clock()
    try:
        battle = battles.start(db, user, start.arena_challenge_id, start.input_text, now, daily_battle_limit)
    except (
        battles.ArenaChallengeClosed,
        battles.NotAnArenaEvaluator,
        battles.InvalidInputText,
        battles.NotEnoughArenaModels,
    ) as exc:
        raise _refusal(exc) from None
    except battles.OpenBattleExists as exc:
        # Not an HTTPException: the body carries the Open Battle's id next to
        # the detail, so the page can take the user to it.
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "Vote on your Open Battle before starting another.", "battle_id": str(exc.battle_id)},
        )
    except battles.AnswersNotReady:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="The AIs have not answered yet. You can grade when all answers are ready.",
        ) from None
    except battles.QuestionsBeingTranslated:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="The questions are still being translated. Try again in a minute.",
        ) from None
    except battles.DailyBattleLimitReached as exc:
        return _daily_limit_response(exc, now)
    if battle.status is BattleStatus.GENERATING:
        battle_queue.add_task(BattleTask(battle_id=battle.id))
    return BattleStarted(id=battle.id, status=battle.status)


def _daily_limit_response(exc: battles.DailyBattleLimitReached, now) -> JSONResponse:
    """429 with the limit, the number used and when it resets, plus
    Retry-After in seconds, as for the daily Submission limit."""
    retry_after = max(int((exc.resets_at - now).total_seconds()), 0)
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={
            "detail": f"You have used your {exc.limit} Battles for today. "
            f"The limit resets at {exc.resets_at:%Y-%m-%d %H:%M} UTC.",
            "limit": exc.limit,
            "used": exc.used,
            "resets_at": utc_timestamp(exc.resets_at),
        },
        headers={"Retry-After": str(retry_after)},
    )


@router.get(
    "/open",
    response_model=BattleRead,
    summary="Read your Open Battle",
    responses={**NOT_SIGNED_IN, 204: {"description": "You have no Open Battle."}},
)
def read_open_battle(db: db_dependency, user: user_dependency):
    """Your Battle that is generating or ready, so the Arena page can resume
    it; 204 when there is none. Never names the models, not even for
    admins: it is not voted on yet."""
    battle = battles.open_battle_of(db, user)
    if battle is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return starter_read(battle)


@router.get(
    "/quota",
    response_model=BattleQuotaRead,
    summary="Read your Daily Battle Limit for today",
    responses={**NOT_SIGNED_IN},
)
def read_quota(
    db: db_dependency,
    user: user_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
    daily_battle_limit: Annotated[int, Depends(arena_daily_battle_limit)],
):
    """Battles started today (UTC) and left, Failed Battles aside, and when
    the count resets. Admins are ``exempt`` and never refused for the limit."""
    return BattleQuotaRead.from_quota(battles.quota(db, user, clock(), daily_battle_limit))


@router.get(
    "/{battle_id:uuid}",
    response_model=Union[BattleAdminRead, BattleRead],
    summary="Read a Battle (its starter or an admin)",
    responses={**NOT_SIGNED_IN, **NOT_FOUND},
)
def read_battle(db: db_dependency, user: user_dependency, battle: Battle = Depends(_readable_battle_or_404)):
    """Input, status and, once ready, both outputs. Model ids and names are
    included only once the Battle is voted on; admins always see them, with
    each side's usage and the error of a Failed Battle."""
    return _read(db, battle, user)


@router.post(
    "/{battle_id:uuid}/vote",
    response_model=Union[BattleAdminRead, BattleRead],
    summary="Vote on a ready Battle (its starter only)",
    responses={
        **NOT_SIGNED_IN,
        **NOT_FOUND,
        403: {"description": "Only the Battle's starter may vote (an admin reading it is refused)."},
        409: {"description": "The Battle is not ready: still generating, failed, or already voted."},
    },
)
def vote_on_battle(
    vote: BattleVote,
    db: db_dependency,
    user: user_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
    battle: Battle = Depends(_readable_battle_or_404),
):
    """Accepted once, while the Battle is ready, even if one of its Arena
    Models was disabled or its Arena Challenge Closed meanwhile. Moves both
    Arena Models' Ratings in the Arena Challenge. Answers with the voted
    Battle, which now names both models; Rating changes are never returned."""
    try:
        voted = battles.vote(db, user, battle.id, vote.result, clock(), note=vote.note)
    except battles.NotAnArenaEvaluator:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="You no longer have permission to vote in this evaluation."
        )
    except battles.NotTheStarter:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Only the user who started this Battle can vote on it."
        ) from None
    except battles.NotReadyToVote:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="This Battle cannot be voted on: it is not ready, or already voted."
        ) from None
    return _read(db, voted, user)


@router.post(
    "/{battle_id:uuid}/skip",
    response_model=Union[BattleAdminRead, BattleRead],
    summary="Skip your Open Battle without voting (its starter only)",
    responses={
        **NOT_SIGNED_IN,
        **NOT_FOUND,
        403: {"description": "Only the Battle's starter may skip it."},
        409: {"description": "The Battle is not Open: already voted, skipped or failed."},
    },
)
def skip_battle(
    db: db_dependency,
    user: user_dependency,
    body: Optional[BattleSkip] = None,
    battle: Battle = Depends(_readable_battle_or_404),
):
    """Moves on from a generating or ready Battle: it becomes ``skipped``, no
    Rating moves, and the next Battle can start. It still counts toward the
    Daily Battle Limit. An optional note is kept with it. The models stay
    hidden."""
    try:
        skipped = battles.skip(db, user, battle.id, note=body.note if body else None)
    except battles.NotTheStarter:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only the user who started this Battle can skip it.") from None
    except battles.NotOpen:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="This Battle cannot be skipped: it is already voted, skipped or failed."
        ) from None
    return _read(db, skipped, user)


NOTE_NOT_FOUND = {404: {"description": "No such Battle, it is someone else's, or it has no such note."}}
NOT_THE_STARTER = {403: {"description": "Only the Battle's starter may write its notes."}}


def _note_refusal(exc: Exception) -> HTTPException:
    if isinstance(exc, battles.NotTheStarter):
        return HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Only the user who started this Battle can write notes on it."
        )
    if isinstance(exc, response_notes.NotReadyForNotes):
        return HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Notes can be added or deleted only before you vote or skip.",
        )
    if isinstance(exc, response_notes.InvalidSelection):
        return HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="That selection is not in this response. Select the words again."
        )
    if isinstance(exc, response_notes.NoteNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail="Note not found")
    raise TypeError(f"not a note refusal: {exc!r}")


@router.post(
    "/{battle_id:uuid}/notes",
    response_model=ResponseNoteRead,
    status_code=status.HTTP_201_CREATED,
    summary="Add a note on words of a response (the Battle's starter only)",
    responses={
        **NOT_SIGNED_IN,
        **NOT_FOUND,
        **NOT_THE_STARTER,
        400: {"description": "The range is not some words of that response."},
        409: {"description": "The Battle is not ready: still generating, failed, voted or skipped."},
    },
)
def add_response_note(
    body: ResponseNoteCreate,
    db: db_dependency,
    user: user_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
    battle: Battle = Depends(_readable_battle_or_404),
):
    """Accepted while the Battle is ready, so every note starts blind. The
    quote is taken from the stored response."""
    try:
        note = response_notes.add(
            db,
            user,
            battle.id,
            side=body.side,
            version=body.version,
            start_offset=body.start_offset,
            end_offset=body.end_offset,
            comment=body.comment,
            now=clock(),
        )
    except (battles.NotTheStarter, response_notes.NotReadyForNotes, response_notes.InvalidSelection) as exc:
        raise _note_refusal(exc) from None
    return note_read(note)


@router.patch(
    "/{battle_id:uuid}/notes/{note_id:uuid}",
    response_model=ResponseNoteRead,
    summary="Update a response note's comment (the Battle's starter only)",
    responses={**NOT_SIGNED_IN, **NOTE_NOT_FOUND, **NOT_THE_STARTER},
)
def update_response_note(
    note_id: uuid.UUID,
    body: ResponseNoteUpdate,
    db: db_dependency,
    user: user_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
    battle: Battle = Depends(_readable_battle_or_404),
):
    """Accepted after the Vote or the Skip too: the note is then marked
    ``edited_after_battle``, and admins still see the earlier comment."""
    try:
        note = response_notes.update(db, user, battle.id, note_id, body.comment, clock())
    except (battles.NotTheStarter, response_notes.NoteNotFound) as exc:
        raise _note_refusal(exc) from None
    return note_read(note)


@router.delete(
    "/{battle_id:uuid}/notes/{note_id:uuid}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a response note (the Battle's starter only)",
    responses={
        **NOT_SIGNED_IN,
        **NOTE_NOT_FOUND,
        **NOT_THE_STARTER,
        409: {"description": "The Battle was already voted on or skipped."},
    },
)
def delete_response_note(
    note_id: uuid.UUID,
    db: db_dependency,
    user: user_dependency,
    battle: Battle = Depends(_readable_battle_or_404),
):
    """Accepted while the Battle is ready."""
    try:
        response_notes.delete(db, user, battle.id, note_id)
    except (battles.NotTheStarter, response_notes.NotReadyForNotes, response_notes.NoteNotFound) as exc:
        raise _note_refusal(exc) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
