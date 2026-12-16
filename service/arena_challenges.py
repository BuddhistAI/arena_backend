"""Arena Challenges of the Zero-shot Arena: create (with its starting Arena
Model Pool), list, rename, Close, delete, and Try prompt (see GLOSSARY.md,
RFC 4).

This module owns the rule that an Arena Challenge's type, Arena Prompt and
languages never change (ADR 0002): nothing here writes them after ``create``.
"""

import datetime
import uuid
import sqlite3
from typing import Callable, List, Optional, Union

from psycopg2.errors import ForeignKeyViolation
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.user import User
from models.arena_challenge import ArenaChallengeStatus, ArenaChallenge
from ports.model_gateway import GENERATION_SETTINGS, Completion, ModelGateway
from ports.object_storage import ObjectStorage, private_key
from schemas.arena_challenges import ArenaChallengeCreate, ArenaChallengeFromSkill
from service import arena_model_pool, script_tool
from service.arena_skills import ImportedSkill, SkillUpload


class ArenaChallengeNotFound(Exception):
    """No Arena Challenge has this id. The API answers it with 404 "Arena
    Challenge not found" wherever it is raised (``main.py``)."""


class AlreadyClosed(Exception):
    """The Arena Challenge is Closed already; Closing is final."""


class NoRunnableScripts(Exception):
    """Models were to run the skill's scripts, but it has none they can."""


class HasBattles(Exception):
    """The Arena Challenge has Battles, so deleting it would lose Votes and
    Ratings."""


def skill_snapshot_key(arena_challenge_id: uuid.UUID) -> str:
    """Where the snapshot of an Arena Challenge's imported skill is stored."""
    return private_key("arena", "skills", f"{arena_challenge_id}.zip")


def skill_upload_key(arena_challenge_id: uuid.UUID) -> str:
    """A new key for the zip an admin uploaded, laid out like a Challenge's
    uploads: ``challenges/<id>/<upload id>/<file name>``. Private, as it may
    hold files that are not part of the Arena Prompt."""
    return private_key("arena", "challenges", str(arena_challenge_id), uuid.uuid4().hex, "skill.zip")


def create(
    db: Session,
    gateway: ModelGateway,
    fields: Union[ArenaChallengeCreate, ArenaChallengeFromSkill],
    creator: User,
    now: datetime.datetime,
    skill: Optional[ImportedSkill] = None,
    storage: Optional[ObjectStorage] = None,
    commit: bool = True,
) -> ArenaChallenge:
    """Store a new Arena Challenge, Live at once, with its starting models as
    its Arena Model Pool, so Battles can start in it straight away.

    Args:
        db: The session; committed here. Nothing is stored on refusal.
        gateway: The model gateway, asked once whether an inference provider
            offers every starting model.
        fields: Name, type, languages, access, starting models, and the
            Arena Prompt or, with ``skill``, whether models run its scripts.
        creator: The admin creating it.
        now: Its creation time, naive UTC.
        skill: The loaded skill, with ``ArenaChallengeFromSkill``: its
            prompt becomes the Arena Prompt, and a snapshot of its files is
            stored, with the zip it was uploaded as, if any. None when ``fields.prompt`` is the Arena Prompt.
        storage: Where the skill's files are stored; needed with ``skill``.

    Returns:
        The stored Arena Challenge.

    Raises:
        arena_model_pool.ModelNotOffered: naming every starting model no
            inference provider offers as a text model that is not a ``:free``
            variant.
        arena_model_pool.ModelsWithoutTools: Models run the scripts, and
            it names every starting model that cannot call tools.
        NoRunnableScripts: Models run the scripts, and the skill has no
            script the sandbox can run.
        ModelGatewayError: An inference provider could not be asked.
    """
    cards = None
    if isinstance(fields, ArenaChallengeCreate) and fields.configurations:
        from service.configurations import validate_cards
        cards = [card.model_dump() for card in fields.configurations]
        validate_cards(db, cards, creator)
    scripts_enabled = skill is not None and fields.scripts_enabled
    if scripts_enabled and not script_tool.runnable_scripts(skill.contents):
        raise NoRunnableScripts()
    starting_models = arena_model_pool.offered_by_id(
        gateway, [card["model_id"] for card in cards] if cards else fields.model_ids, needs_tools=scripts_enabled
    )
    if cards:
        from service.configurations import SCRIPTS
        without_tools = [card["model_id"] for card in cards
                         if card["harness"] == SCRIPTS and not starting_models[card["model_id"]].supports_tools]
        if without_tools:
            raise arena_model_pool.ModelsWithoutTools(list(dict.fromkeys(without_tools)))
    arena_challenge = ArenaChallenge(
        id=uuid.uuid4(),
        name=fields.name,
        type=fields.type,
        source_language=fields.source_language,
        target_language=fields.target_language,
        prompt=skill.prompt if skill is not None else fields.prompt,
        scripts_enabled=scripts_enabled,
        description=fields.description or None,
        status=ArenaChallengeStatus.LIVE,
        access=fields.access,
        created_by=creator.id,
        created_at=now,
    )
    stored = []
    try:
        if skill is not None:
            snapshot_key, upload_key = skill_snapshot_key(arena_challenge.id), None
            storage.put(snapshot_key, skill.snapshot(), content_type="application/zip")
            stored.append(snapshot_key)
            if isinstance(skill.origin, SkillUpload):
                upload_key = skill_upload_key(arena_challenge.id)
                storage.put(upload_key, skill.origin.data, content_type="application/zip")
                stored.append(upload_key)
            arena_challenge.skill_source = skill.record(snapshot_key, upload_key)
        db.add(arena_challenge)
        db.flush()
        participants, records = starting_models.values(), []
        if cards:
            from service.configurations import prepare
            participants, records = prepare(db, cards, starting_models, fields.prompt)
        arena_model_pool.put_in_pool(db, arena_challenge.id, participants, creator, now)
        for record in records:
            record.arena_id = arena_challenge.id
            db.add(record)
        if commit:
            db.commit()
        else:
            db.flush()
    except Exception:
        db.rollback()
        for key in stored:
            storage.delete(key)
        raise
    db.refresh(arena_challenge)
    return arena_challenge


def list_all(db: Session) -> List[ArenaChallenge]:
    """Every Arena Challenge, Live and Closed, newest first."""
    return db.query(ArenaChallenge).order_by(ArenaChallenge.created_at.desc()).all()


def get(db: Session, arena_challenge_id: uuid.UUID) -> Optional[ArenaChallenge]:
    """The Arena Challenge with this id, or None."""
    return db.get(ArenaChallenge, arena_challenge_id)


def rename(
    db: Session, arena_challenge: ArenaChallenge, name: Optional[str], description: Optional[str] = None
) -> ArenaChallenge:
    """Change the display name and/or the card description, the only things
    about an Arena Challenge that may change. Its Ratings are unaffected.

    Args:
        db: The session; committed here.
        arena_challenge: The Arena Challenge, Live or Closed.
        name: The new display name, or None to keep it.
        description: The new description, "" to remove it, or None to keep it.

    Returns:
        The changed Arena Challenge.
    """
    if name is not None:
        arena_challenge.name = name
    if description is not None:
        arena_challenge.description = description or None
    db.commit()
    db.refresh(arena_challenge)
    return arena_challenge


def close(db: Session, arena_challenge: ArenaChallenge, now: datetime.datetime) -> ArenaChallenge:
    """Close a Live Arena Challenge for good: no new Battles, its Arena
    Leaderboard stays. Nothing reopens it.

    Args:
        db: The session; committed here.
        arena_challenge: The Arena Challenge to Close.
        now: The closing time, naive UTC.

    Returns:
        The Closed Arena Challenge.

    Raises:
        AlreadyClosed: It was Closed before; its closing time is kept.
    """
    # Locked so that two Closes at once cannot both set the closing time.
    db.refresh(arena_challenge, with_for_update=True)
    if arena_challenge.status is ArenaChallengeStatus.CLOSED:
        db.rollback()
        raise AlreadyClosed()
    arena_challenge.status = ArenaChallengeStatus.CLOSED
    arena_challenge.closed_at = now
    db.commit()
    db.refresh(arena_challenge)
    return arena_challenge


def delete(
    db: Session, arena_challenge: ArenaChallenge, storage: Optional[Callable[[], ObjectStorage]] = None
) -> None:
    """Delete an Arena Challenge that has no Battles yet, e.g. one with a typo
    in its Arena Prompt.

    The database decides whether it has Battles: Battles (and Ratings)
    reference their Arena Challenge with a foreign key that does not cascade,
    so the delete fails while any exist, even one started a moment ago.

    Args:
        db: The session; committed here, or rolled back on refusal.
        arena_challenge: The Arena Challenge to delete.
        storage: Gives the object storage its skill's files are in, if it
            has a skill; they are removed once the row is gone.

    Raises:
        HasBattles: A Battle (or anything else) still references it.
    """
    skill = arena_challenge.skill_source or {}
    stored = [key for key in (skill.get("snapshot_key"), skill.get("upload_key")) if key]
    db.delete(arena_challenge)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if isinstance(exc.orig, ForeignKeyViolation) or (
            isinstance(exc.orig, sqlite3.IntegrityError) and getattr(exc.orig, "sqlite_errorcode", None) == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY
        ):
            raise HasBattles() from exc
        raise
    if storage is not None:
        for key in stored:
            storage().delete(key)


def try_prompt(gateway: ModelGateway, model_id: str, prompt: str, text: str) -> Completion:
    """Run a draft Arena Prompt once on ``model_id`` with sample ``text``,
    exactly as a Battle side would run it. Stores nothing, counts toward no
    limit and moves no Rating.

    Raises:
        ModelGatewayTimeout: The model did not answer in time.
        ModelGatewayError: The call failed.
    """
    return gateway.complete(model_id, system=prompt, user=text, settings=GENERATION_SETTINGS)
