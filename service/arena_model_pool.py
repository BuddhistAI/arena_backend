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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.arena_challenge import ArenaChallenge, ArenaChallengeStatus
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


class AlreadyInPool(Exception):
    """The model is already in this Arena Challenge's pool."""


class NotInPool(Exception):
    """The model is not in this Arena Challenge's pool."""


class PoolOfClosedArenaChallenge(Exception):
    """The Arena Challenge is Closed, so its pool cannot change."""


class ArenaModelNotFound(Exception):
    """No Arena Model has this id."""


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


def openrouter_listing(
    db: Session, gateway: ModelGateway, arena_challenge: ArenaChallenge
) -> PoolAgainstOpenRouter:
    """The listed text models that are not ``:free`` variants, newest
    first, each marked in the Arena Challenge's pool or not, and the pool's
    members no configured inference provider lists any more. Where models
    run the skill's scripts, those that cannot are left out. Raises
    ``ModelGatewayError``."""
    listed = gateway.list_models()
    members = pool(db, arena_challenge.id)
    member_ids = {member.id for member in members}
    listed_ids = {model.id for model in listed}
    return PoolAgainstOpenRouter(
        models=[
            OpenRouterListing(model=model, in_pool=model.id in member_ids)
            for model in _newest_first(model for model in listed if _can_join_a_pool(model))
            if model.supports_tools or not arena_challenge.scripts_enabled
        ],
        removed_by_openrouter=[member for member in members if member.id not in listed_ids],
    )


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


def add_model(
    db: Session,
    gateway: ModelGateway,
    arena_challenge: ArenaChallenge,
    model_id: str,
    admin: User,
    now: datetime.datetime,
) -> PoolMember:
    """Add the listed model ``model_id`` to the Arena Challenge's pool,
    so its new Battles can draw it.

    Raises:
        PoolOfClosedArenaChallenge: the Arena Challenge is Closed.
        AlreadyInPool: it is in this pool already.
        ModelNotOffered: no inference provider lists it as a text model that
            is not a ``:free`` variant.
        ModelsWithoutTools: it cannot run the skill's scripts, which this
            Arena Challenge's Battles let models do.
        ModelGatewayError: An inference provider could not be asked.
    """
    try:
        _lock_live(db, arena_challenge)
        if _entry(db, arena_challenge.id, model_id) is not None:
            raise AlreadyInPool(model_id)
        offered = offered_by_id(gateway, [model_id], needs_tools=arena_challenge.scripts_enabled)
        put_in_pool(db, arena_challenge.id, offered.values(), admin, now)
        db.commit()
    except IntegrityError:  # another admin added it a moment ago
        db.rollback()
        raise AlreadyInPool(model_id) from None
    except Exception:
        db.rollback()
        raise
    return _member(_entry(db, arena_challenge.id, model_id), db.get(ArenaModel, model_id))


def remove_model(db: Session, arena_challenge: ArenaChallenge, model_id: str) -> None:
    """Take an Arena Model out of the Arena Challenge's pool, so its new
    Battles no longer draw it. The Arena Model, its Rating there and its
    Battles stay, and Votes on its ready Battles still count.

    Raises:
        PoolOfClosedArenaChallenge: the Arena Challenge is Closed.
        NotInPool: it is not in this pool.
    """
    try:
        _lock_live(db, arena_challenge)
        entry = _entry(db, arena_challenge.id, model_id)
        if entry is None:
            raise NotInPool(model_id)
        db.delete(entry)
        db.commit()
    except Exception:
        db.rollback()
        raise


def rename_model(db: Session, model_id: str, display_name: str) -> ArenaModel:
    """Change an Arena Model's display name, in every pool and on every
    Arena Leaderboard.

    Raises:
        ArenaModelNotFound: no Arena Model has the id.
    """
    arena_model = db.get(ArenaModel, model_id)
    from models.configuration import Configuration
    if db.query(Configuration).filter(Configuration.id == model_id, Configuration.settings.isnot(None)).first():
        from fastapi import HTTPException
        raise HTTPException(409, "Configuration names are frozen.")
    if arena_model is None:
        raise ArenaModelNotFound(model_id)
    arena_model.display_name = display_name
    db.commit()
    db.refresh(arena_model)
    return arena_model


def _lock_live(db: Session, arena_challenge: ArenaChallenge) -> None:
    # Shared lock, as a Battle start takes: a Close waits for this change to
    # finish, and a change waits for a Close.
    db.refresh(arena_challenge, with_for_update={"read": True})
    from models.configuration import Configuration
    from fastapi import HTTPException
    if db.query(Configuration).filter(Configuration.arena_id == arena_challenge.id, Configuration.settings.isnot(None)).first():
        raise HTTPException(409, "Create a revision to change the published configurations.")
    if arena_challenge.status is ArenaChallengeStatus.CLOSED:
        raise PoolOfClosedArenaChallenge()


def _entry(db: Session, arena_challenge_id: uuid.UUID, model_id: str):
    return db.get(ArenaModelPoolEntry, (arena_challenge_id, model_id))


def _member(entry: ArenaModelPoolEntry, arena_model: ArenaModel) -> PoolMember:
    return PoolMember(
        id=arena_model.id,
        display_name=arena_model.display_name,
        added_by=entry.added_by,
        added_at=entry.added_at,
    )
