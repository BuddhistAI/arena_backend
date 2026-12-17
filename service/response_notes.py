"""Response notes: an evaluator's comments on words they selected in a
Battle's responses (``models.battle_response_note``).

Notes are added and deleted only while the Battle is ready, so all of them
were begun blind. A comment can still be updated after the Vote or the Skip;
the note then keeps the comment it had before.
"""

import datetime
import uuid
from typing import Optional

from sqlalchemy.orm import Session

from models.battle import Battle, BattleStatus, Side
from models.battle_response_note import BattleResponseNote, ResponseVersion
from models.user import User
from service.battles import NotTheStarter

CLOSED_STATUSES = (BattleStatus.VOTED, BattleStatus.SKIPPED)


class NotReadyForNotes(Exception):
    """The Battle is not ``ready``, so notes cannot be added or deleted."""


class NoteNotFound(Exception):
    """The Battle has no response note with this id."""


class InvalidSelection(Exception):
    """The selected range is not some words of that response."""


def _locked_battle(db: Session, user: User, battle_id: uuid.UUID) -> Battle:
    """The Battle, locked so a note and the Vote never cross."""
    battle = db.query(Battle).filter(Battle.id == battle_id).populate_existing().with_for_update().one()
    if battle.user_id != user.id:
        raise NotTheStarter()
    return battle


def _note(db: Session, battle: Battle, note_id: uuid.UUID) -> BattleResponseNote:
    note = db.get(BattleResponseNote, note_id, populate_existing=True)
    if note is None or note.battle_id != battle.id:
        raise NoteNotFound()
    return note


def response_text(battle: Battle, side: Side, version: ResponseVersion) -> Optional[str]:
    """The stored response a note points into; None if there is none."""
    suffix = "_translated" if version is ResponseVersion.TRANSLATED else ""
    return getattr(battle, f"output_{side}{suffix}")


def add(
    db: Session,
    user: User,
    battle_id: uuid.UUID,
    *,
    side: Side,
    version: ResponseVersion,
    start_offset: int,
    end_offset: int,
    comment: str,
    now: datetime.datetime,
) -> BattleResponseNote:
    """Add ``user``'s note on their ready Battle. The quote is copied from the
    stored response, so it always matches the range.

    Raises:
        NotTheStarter, NotReadyForNotes, InvalidSelection.
    """
    try:
        battle = _locked_battle(db, user, battle_id)
        if battle.status is not BattleStatus.READY:
            raise NotReadyForNotes()
        text = response_text(battle, side, version)
        if text is None or not 0 <= start_offset < end_offset <= len(text):
            raise InvalidSelection()
        quote = text[start_offset:end_offset]
        if not quote.strip():
            raise InvalidSelection()
        note = BattleResponseNote(
            battle_id=battle.id,
            side=side,
            version=version,
            start_offset=start_offset,
            end_offset=end_offset,
            quote=quote,
            comment=comment,
            created_at=now,
            updated_at=now,
        )
        db.add(note)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(note)
    return note


def update(
    db: Session, user: User, battle_id: uuid.UUID, note_id: uuid.UUID, comment: str, now: datetime.datetime
) -> BattleResponseNote:
    """Change a note's comment, whether or not the Battle was voted on. The
    first change after the Vote or the Skip keeps the earlier comment.

    Raises:
        NotTheStarter, NoteNotFound.
    """
    try:
        battle = _locked_battle(db, user, battle_id)
        note = _note(db, battle, note_id)
        if comment != note.comment:
            if battle.status in CLOSED_STATUSES and note.comment_before_edit is None:
                note.comment_before_edit = note.comment
            note.comment = comment
            note.updated_at = now
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(note)
    return note


def delete(db: Session, user: User, battle_id: uuid.UUID, note_id: uuid.UUID) -> None:
    """Delete a note of ``user``'s ready Battle.

    Raises:
        NotTheStarter, NotReadyForNotes, NoteNotFound.
    """
    try:
        battle = _locked_battle(db, user, battle_id)
        note = _note(db, battle, note_id)
        if battle.status is not BattleStatus.READY:
            raise NotReadyForNotes()
        db.delete(note)
        db.commit()
    except Exception:
        db.rollback()
        raise
