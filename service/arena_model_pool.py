"""Arena Model Pool: the OpenRouter models admins have hand-picked for
Battles (see GLOSSARY.md and ADR 0004).

Only text models that are not ``:free`` variants can join the pool; admins
pick them from OpenRouter's live list, newest first.
"""

from dataclasses import dataclass
from typing import List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.arena_model import ArenaModel
from models.user import User
from ports.model_gateway import GatewayModel, ModelGateway


class ModelNotOffered(Exception):
    """OpenRouter does not list the id as a text model that is not ``:free``."""


class AlreadyInPool(Exception):
    """The model is already in the Arena Model Pool."""


class NotInPool(Exception):
    """No Arena Model has this id."""


@dataclass(frozen=True)
class OpenRouterListing:
    """A model the admin can pick, and whether it is already in the pool."""

    model: GatewayModel
    in_pool: bool


def _can_join_the_pool(model: GatewayModel) -> bool:
    return model.is_text_model and not model.is_free_variant


@dataclass(frozen=True)
class PoolAgainstOpenRouter:
    """One live OpenRouter fetch, read against the pool.

    Attributes:
        models: what the admin can pick, newest first, each marked in the
            pool or not.
        removed_by_openrouter: pool entries OpenRouter no longer lists at all,
            by display name. Nothing happens to them unless an admin acts.
    """

    models: List[OpenRouterListing]
    removed_by_openrouter: List[ArenaModel]


def openrouter_listing(db: Session, gateway: ModelGateway) -> PoolAgainstOpenRouter:
    """OpenRouter's text models that are not ``:free`` variants, newest
    first, each marked in the pool or not, and the pool entries OpenRouter no
    longer lists. Raises ``ModelGatewayError``."""
    listed = gateway.list_models()
    candidates = [model for model in listed if _can_join_the_pool(model)]
    candidates.sort(key=lambda model: (-model.released_at.timestamp(), model.id))
    entries = pool(db)
    pool_ids = {entry.id for entry in entries}
    listed_ids = {model.id for model in listed}
    return PoolAgainstOpenRouter(
        models=[OpenRouterListing(model=model, in_pool=model.id in pool_ids) for model in candidates],
        removed_by_openrouter=[entry for entry in entries if entry.id not in listed_ids],
    )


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


def update_model(
    db: Session, model_id: str, *, display_name: Optional[str] = None, enabled: Optional[bool] = None
) -> ArenaModel:
    """Change an Arena Model's display name or enabled flag; ``None`` leaves
    a field as it is. Disabling takes the model out of new Battles only: its
    Ratings and past Battles stay.

    Raises:
        NotInPool: no Arena Model has the id.
    """
    arena_model = db.get(ArenaModel, model_id)
    if arena_model is None:
        raise NotInPool(model_id)
    if display_name is not None:
        arena_model.display_name = display_name
    if enabled is not None:
        arena_model.enabled = enabled
    db.commit()
    db.refresh(arena_model)
    return arena_model
