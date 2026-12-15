"""An Arena Challenge's Arena Model Pool: ``/arena/challenges/{id}/models``
(admin). Model ids contain ``/``, so routes that take one use a ``:path``
parameter."""

from typing import Annotated, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from auth import require_signed_in_admin
from database import get_db
from models.arena_challenge import ArenaChallenge
from models.user import User
from ports.clock import Clock, get_clock
from ports.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway
from routers.arena_challenges import arena_challenge_or_404
from routers.arena_models import gateway_failed
from schemas.arena_model import (
    ArenaModelAdd,
    OpenRouterPoolListRead,
    OpenRouterPoolModelRead,
    PoolMemberRead,
)
from service import arena_model_pool

router = APIRouter(prefix="/arena/challenges/{arena_challenge_id}/models", tags=["arena-models"])

db_dependency = Annotated[Session, Depends(get_db)]
admin_dependency = Annotated[User, Depends(require_signed_in_admin)]
arena_challenge_dependency = Annotated[ArenaChallenge, Depends(arena_challenge_or_404)]
gateway_dependency = Annotated[ModelGateway, Depends(get_model_gateway)]

NOT_FOUND = {404: {"description": "No Arena Challenge has this id."}}
CLOSED = "This Arena Challenge is Closed, so its Arena Model Pool cannot change."


@router.get("", response_model=List[PoolMemberRead], responses=NOT_FOUND)
def list_pool(db: db_dependency, _admin: admin_dependency, arena_challenge: arena_challenge_dependency):
    """The Arena Models new Battles in this Arena Challenge draw from, by
    display name. Needs no inference provider's key."""
    return arena_model_pool.pool(db, arena_challenge.id)


@router.get("/openrouter", response_model=OpenRouterPoolListRead, responses=NOT_FOUND)
def list_openrouter_models(
    db: db_dependency,
    _admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    gateway: gateway_dependency,
):
    """The text models OpenRouter and the configured inference providers
    list that are not ``:free`` variants, newest first, each marked in this
    pool or not, and this pool's members no configured inference provider
    lists any more (``removed_by_openrouter``). Fetched live on every
    call."""
    try:
        listing = arena_model_pool.openrouter_listing(db, gateway, arena_challenge)
    except ModelGatewayError as exc:
        raise gateway_failed(exc) from None
    return OpenRouterPoolListRead(
        models=[OpenRouterPoolModelRead.from_model(entry.model, in_pool=entry.in_pool) for entry in listing.models],
        removed_by_openrouter=listing.removed_by_openrouter,
    )


@router.post(
    "",
    response_model=PoolMemberRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        **NOT_FOUND,
        400: {
            "description": "No inference provider lists the id as a text model that is not :free, or models "
            "run the skill's scripts here and this one cannot call tools."
        },
        409: {"description": "It is in this pool already, or the Arena Challenge is Closed."},
        502: {"description": "An inference provider failed."},
        503: {"description": "No inference provider is configured."},
    },
)
def add_model(
    body: ArenaModelAdd,
    db: db_dependency,
    admin: admin_dependency,
    arena_challenge: arena_challenge_dependency,
    gateway: gateway_dependency,
    clock: Annotated[Clock, Depends(get_clock)],
):
    """Add a model from the model list to this pool, so new Battles here can
    draw it. A model new to the Arena gets its inference provider's name for
    it as its display name; one already in another pool keeps its own."""
    try:
        return arena_model_pool.add_model(db, gateway, arena_challenge, body.id, admin, clock())
    except arena_model_pool.PoolOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_model_pool.AlreadyInPool:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"{body.id} is already in this Arena Model Pool."
        ) from None
    except arena_model_pool.ModelNotOffered:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"No inference provider lists {body.id} as a text model that can join an Arena Model Pool.",
        ) from None
    except arena_model_pool.ModelsWithoutTools:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"{body.id} cannot call tools, and models run the skill's scripts in this Arena Challenge.",
        ) from None
    except ModelGatewayError as exc:
        raise gateway_failed(exc) from None


@router.delete(
    "/{model_id:path}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        404: {"description": "No Arena Challenge has this id, or the model is not in its pool."},
        409: {"description": "The Arena Challenge is Closed."},
    },
)
def remove_model(
    model_id: str, db: db_dependency, _admin: admin_dependency, arena_challenge: arena_challenge_dependency
):
    """Take the model out of this pool: new Battles here no longer draw it.
    Its Rating and Votes stay on this Arena Leaderboard, Votes on its ready
    Battles still count, and adding it back keeps its Rating."""
    try:
        arena_model_pool.remove_model(db, arena_challenge, model_id)
    except arena_model_pool.PoolOfClosedArenaChallenge:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOSED) from None
    except arena_model_pool.NotInPool:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=f"{model_id} is not in this Arena Model Pool."
        ) from None
