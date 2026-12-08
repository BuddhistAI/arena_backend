"""Arena Model Pool admin API: ``/arena/models``.

Model ids contain ``/``, so routes that take one use a ``:path`` parameter.
"""

from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from auth import get_optional_user
from database import get_db
from models.user import ADMIN_ROLE, User
from ports.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway
from schemas.arena_model import (
    ArenaModelCreate,
    ArenaModelRead,
    ArenaModelUpdate,
    OpenRouterListRead,
    OpenRouterModelRead,
    price_per_million,
)
from service import arena_model_pool

router = APIRouter(prefix="/arena/models", tags=["arena-models"])

db_dependency = Annotated[Session, Depends(get_db)]


def require_signed_in_admin(user: Optional[User] = Depends(get_optional_user)) -> User:
    """The signed-in admin: 401 without a token, 403 for anyone else."""
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    if user.role != ADMIN_ROLE:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Not allowed: this action requires the admin role."
        )
    return user


admin_dependency = Annotated[User, Depends(require_signed_in_admin)]
gateway_dependency = Annotated[ModelGateway, Depends(get_model_gateway)]


def _gateway_failed(exc: ModelGatewayError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"OpenRouter failed: {exc}")


@router.get("/openrouter", response_model=OpenRouterListRead)
def list_openrouter_models(db: db_dependency, _admin: admin_dependency, gateway: gateway_dependency):
    """OpenRouter's text models that are not ``:free`` variants, newest
    first, each marked in the pool or not, and the pool entries OpenRouter no
    longer lists. Fetched live on every call."""
    try:
        listing = arena_model_pool.openrouter_listing(db, gateway)
    except ModelGatewayError as exc:
        raise _gateway_failed(exc) from None
    return OpenRouterListRead(
        models=[
            OpenRouterModelRead(
                id=entry.model.id,
                name=entry.model.name,
                released_at=entry.model.released_at,
                prompt_price_per_million=price_per_million(entry.model.prompt_price),
                completion_price_per_million=price_per_million(entry.model.completion_price),
                in_pool=entry.in_pool,
            )
            for entry in listing.models
        ],
        removed_by_openrouter=listing.removed_by_openrouter,
    )


@router.get("", response_model=List[ArenaModelRead])
def list_pool(db: db_dependency, _admin: admin_dependency):
    """Every Arena Model in the pool, enabled or not."""
    return arena_model_pool.pool(db)


@router.post("", response_model=ArenaModelRead, status_code=status.HTTP_201_CREATED)
def add_model(body: ArenaModelCreate, db: db_dependency, admin: admin_dependency, gateway: gateway_dependency):
    """Add a model from OpenRouter's list to the pool, enabled, under
    OpenRouter's name."""
    try:
        return arena_model_pool.add_model(db, gateway, body.id, admin)
    except arena_model_pool.AlreadyInPool:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"{body.id} is already in the Arena Model Pool."
        ) from None
    except arena_model_pool.ModelNotOffered:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"OpenRouter does not list {body.id} as a text model that can join the Arena Model Pool.",
        ) from None
    except ModelGatewayError as exc:
        raise _gateway_failed(exc) from None


@router.patch("/{model_id:path}", response_model=ArenaModelRead)
def update_model(model_id: str, body: ArenaModelUpdate, db: db_dependency, _admin: admin_dependency):
    """Change an Arena Model's display name or enabled flag. There is no
    delete: Arena Models stay so every Rating keeps a name."""
    try:
        return arena_model_pool.update_model(
            db, model_id, display_name=body.display_name, enabled=body.enabled
        )
    except arena_model_pool.NotInPool:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=f"{model_id} is not in the Arena Model Pool."
        ) from None
