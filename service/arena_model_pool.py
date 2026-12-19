"""Arena Model Pools: the models admins hand-pick for each Arena
Challenge's Battles (see GLOSSARY.md and ADR 0004).

Only text models that are not ``:free`` variants can join a pool; admins
pick them from the live list of OpenRouter and the inference providers
configured besides it (ADR 0005), newest first. An Arena Model's row
(its id and display name) is shared by every pool it is in and is
never deleted; a pool is the set of ``ArenaModelPoolEntry`` rows of one Arena
Challenge. Nothing joins or leaves a pool unless an admin acts.
"""

import datetime
import uuid
from dataclasses import dataclass
from typing import Dict, Iterable, List

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from models.arena_model import ArenaModel
from models.arena_model_pool import ArenaModelPoolEntry
from models.user import User
from ports.model_gateway import GatewayModel, ModelGateway


class ModelNotOffered(Exception):
    """No inference provider lists these ids as text models that are not
    ``:free`` variants."""

    def __init__(self, model_ids: List[str]):
        super().__init__(", ".join(model_ids))
        self.model_ids = model_ids


class ModelsWithoutTools(Exception):
    """These models cannot call tools, so they cannot join a pool whose
    Battles let models run the skill's scripts."""

    def __init__(self, model_ids: List[str]):
        super().__init__(", ".join(model_ids))
        self.model_ids = model_ids


@dataclass(frozen=True)
class PoolMember:
    """An Arena Model in one Arena Challenge's pool."""

    id: str
    display_name: str
    added_by: str
    added_at: datetime.datetime


@dataclass(frozen=True)
class OpenRouterListing:
    """A model the admin can pick, and whether it is already in the pool."""

    model: GatewayModel
    in_pool: bool


@dataclass(frozen=True)
class PoolAgainstOpenRouter:
    """One live fetch of the model list, read against one Arena Challenge's
    pool.

    Attributes:
        models: what the admin can pick, newest first, each marked in this
            pool or not.
        removed_by_openrouter: this pool's members no configured inference
            provider lists at all, by display name. Nothing happens to them
            unless an admin acts.
    """

    models: List[OpenRouterListing]
    removed_by_openrouter: List[PoolMember]


def _can_join_a_pool(model: GatewayModel) -> bool:
    return model.is_text_model and not model.is_free_variant


def _newest_first(models: Iterable[GatewayModel]) -> List[GatewayModel]:
    return sorted(models, key=lambda model: (-model.released_at.timestamp(), model.id))


def offered_models(gateway: ModelGateway) -> List[GatewayModel]:
    """The listed text models that are not ``:free`` variants, newest
    first: what can join a pool, and what Try prompt can run. Raises
    ``ModelGatewayError``."""
    return _newest_first(model for model in gateway.list_models() if _can_join_a_pool(model))


def offered_by_id(
    gateway: ModelGateway, model_ids: List[str], needs_tools: bool = False
) -> Dict[str, GatewayModel]:
    """The listed models with these ids, from one live fetch.

    Args:
        needs_tools: Whether they will have to run a skill's scripts.

    Raises:
        ModelNotOffered: naming every id no inference provider offers as a text
            model that is not a ``:free`` variant.
        ModelsWithoutTools: naming every one that cannot call tools, where
            ``needs_tools``.
        ModelGatewayError: An inference provider could not be asked.
    """
    offered = {model.id: model for model in offered_models(gateway)}
    refused = [model_id for model_id in model_ids if model_id not in offered]
    if refused:
        raise ModelNotOffered(refused)
    without_tools = [model_id for model_id in model_ids if not offered[model_id].supports_tools]
    if needs_tools and without_tools:
        raise ModelsWithoutTools(without_tools)
    return {model_id: offered[model_id] for model_id in model_ids}


def pool(db: Session, arena_challenge_id: uuid.UUID) -> List[PoolMember]:
    """The Arena Challenge's pool, by display name."""
    rows = (
        db.query(ArenaModelPoolEntry, ArenaModel)
        .join(ArenaModel, ArenaModel.id == ArenaModelPoolEntry.arena_model_id)
        .filter(ArenaModelPoolEntry.arena_challenge_id == arena_challenge_id)
        .order_by(ArenaModel.display_name, ArenaModel.id)
    )
    return [_member(entry, arena_model) for entry, arena_model in rows]


def pool_model_ids(db: Session, arena_challenge_id: uuid.UUID) -> List[str]:
    """The ids of the Arena Models new Battles in the Arena Challenge can
    draw, in id order."""
    rows = (
        db.query(ArenaModelPoolEntry.arena_model_id)
        .filter(ArenaModelPoolEntry.arena_challenge_id == arena_challenge_id)
        .order_by(ArenaModelPoolEntry.arena_model_id)
    )
    return [row.arena_model_id for row in rows]


def put_in_pool(
    db: Session,
    arena_challenge_id: uuid.UUID,
    models: Iterable[GatewayModel],
    admin: User,
    now: datetime.datetime,
) -> None:
    """Add listed models to the Arena Challenge's pool, in the caller's
    transaction (not committed). An id without an Arena Model yet gets one
    under its inference provider's name for it; an existing one is reused with its display name.
    Raises ``IntegrityError`` if one is in the pool already."""
    for model in models:
        db.execute(
            insert(ArenaModel)
            .values(id=model.id, display_name=model.name, added_by=admin.id)
            .on_conflict_do_nothing(index_elements=[ArenaModel.id])
        )
        db.add(
            ArenaModelPoolEntry(
                arena_challenge_id=arena_challenge_id, arena_model_id=model.id, added_by=admin.id, added_at=now
            )
        )
    db.flush()


def _member(entry: ArenaModelPoolEntry, arena_model: ArenaModel) -> PoolMember:
    return PoolMember(
        id=arena_model.id,
        display_name=arena_model.display_name,
        added_by=entry.added_by,
        added_at=entry.added_at,
    )
