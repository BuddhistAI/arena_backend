"""Arena Model Pool: the OpenRouter models admins have hand-picked for
Battles (see GLOSSARY.md and ADR 0004).

Only text models that are not ``:free`` variants can join the pool; admins
pick them from OpenRouter's live list, newest first.
"""

from dataclasses import dataclass
from typing import List

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.arena_model import ArenaModel
from models.user import User
from ports.model_gateway import GatewayModel, ModelGateway


class ModelNotOffered(Exception):
    """OpenRouter does not list the id as a text model that is not ``:free``."""


class AlreadyInPool(Exception):
    """The model is already in the Arena Model Pool."""


@dataclass(frozen=True)
class OpenRouterListing:
    """A model the admin can pick, and whether it is already in the pool."""

    model: GatewayModel
    in_pool: bool


def _can_join_the_pool(model: GatewayModel) -> bool:
    return model.is_text_model and not model.is_free_variant


def openrouter_listing(db: Session, gateway: ModelGateway) -> List[OpenRouterListing]:
    """OpenRouter's text models that are not ``:free`` variants, newest
    first, each marked in the pool or not. Raises ``ModelGatewayError``."""
    candidates = [model for model in gateway.list_models() if _can_join_the_pool(model)]
    candidates.sort(key=lambda model: (-model.released_at.timestamp(), model.id))
    pool_ids = {model_id for (model_id,) in db.query(ArenaModel.id)}
    return [OpenRouterListing(model=model, in_pool=model.id in pool_ids) for model in candidates]


def pool(db: Session) -> List[ArenaModel]:
    """Every Arena Model, enabled or not, by display name."""
    return db.query(ArenaModel).order_by(ArenaModel.display_name, ArenaModel.id).all()


def add_model(db: Session, gateway: ModelGateway, model_id: str, admin: User) -> ArenaModel:
    """Add the OpenRouter model ``model_id`` to the pool, enabled, under
    OpenRouter's name.

    Raises:
        ModelNotOffered: OpenRouter does not list it as a text model that is
            not a ``:free`` variant.
        AlreadyInPool: it is in the pool already.
        ModelGatewayError: OpenRouter could not be asked.
    """
    if db.get(ArenaModel, model_id) is not None:
        raise AlreadyInPool(model_id)
    offered = {model.id: model for model in gateway.list_models() if _can_join_the_pool(model)}
    if model_id not in offered:
        raise ModelNotOffered(model_id)
    arena_model = ArenaModel(id=model_id, display_name=offered[model_id].name, enabled=True, added_by=admin.id)
    db.add(arena_model)
    try:
        db.commit()
    except IntegrityError:  # another admin added it a moment ago
        db.rollback()
        raise AlreadyInPool(model_id) from None
    db.refresh(arena_model)
    return arena_model
