"""Arena Models: ``/arena/models``. The live list of models that can join an
Arena Model Pool (or run in Try prompt), from OpenRouter and the inference
providers configured besides it, and renaming an Arena Model. The routes keep
their ``/openrouter`` paths.
Each Arena Challenge's pool has its own routes (``routers/arena_model_pool.py``).

Model ids contain ``/``, so routes that take one use a ``:path`` parameter.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from auth import require_signed_in_admin
from database import get_db
from models.user import User
from ports.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway
from schemas.arena_model import ArenaModelRead, ArenaModelRename, OpenRouterListRead, OpenRouterModelRead
from service import arena_model_pool

router = APIRouter(prefix="/arena/models", tags=["arena-models"])

db_dependency = Annotated[Session, Depends(get_db)]
admin_dependency = Annotated[User, Depends(require_signed_in_admin)]
gateway_dependency = Annotated[ModelGateway, Depends(get_model_gateway)]


def gateway_failed(exc: ModelGatewayError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"An inference provider failed: {exc}")


@router.get("/openrouter", response_model=OpenRouterListRead)
def list_openrouter_models(_admin: admin_dependency, gateway: gateway_dependency):
    """The text models OpenRouter and the configured inference providers
    list that are not ``:free`` variants, newest first, fetched live on
    every call: what Try prompt and a new Arena Challenge's starting pool
    can pick from."""
    try:
        models = arena_model_pool.offered_models(gateway)
    except ModelGatewayError as exc:
        raise gateway_failed(exc) from None
    return OpenRouterListRead(models=[OpenRouterModelRead.from_model(model) for model in models])


@router.patch("/{model_id:path}", response_model=ArenaModelRead)
def rename_model(model_id: str, body: ArenaModelRename, db: db_dependency, _admin: admin_dependency):
    """Change an Arena Model's display name, in every Arena Model Pool and on
    every Arena Leaderboard. There is no delete: Arena Models stay so every
    Rating keeps a name."""
    try:
        return arena_model_pool.rename_model(db, model_id, body.display_name)
    except arena_model_pool.ArenaModelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"No Arena Model has the id {model_id}.") from None
