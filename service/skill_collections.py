"""Collections: the named groups admins sort official skills into.

A skill is in one collection or none. Deleting a collection keeps its skills,
and nothing here changes a skill's files or the tests that use it.
"""
import unicodedata
import uuid

from fastapi import HTTPException

from models.configuration import PackageVersion, SkillCollection
from service.platform_terms import clean_names


def describe(collection):
    return {"id": collection.id, "names": collection.names}


def everything(db):
    return db.query(SkillCollection).order_by(SkillCollection.created_at, SkillCollection.id).all()


def get(db, identifier):
    collection = db.get(SkillCollection, identifier)
    if not collection:
        raise HTTPException(404, "Collection not found.")
    return collection


def _key(name):
    """A name as compared: without case, extra spaces or the closing Tibetan
    punctuation. Tibetan vowel signs stay, since they tell words apart."""
    return " ".join(unicodedata.normalize("NFC", name).casefold().split()).rstrip("།་ ")


def _checked(db, raw, ignore=None):
    names = clean_names(raw)
    if not names:
        raise HTTPException(422, "Give the name in at least one language.")
    wanted = {_key(name) for name in names.values()}
    for other in everything(db):
        if other.id != ignore and wanted & {_key(name) for name in other.names.values()}:
            raise HTTPException(409, "A collection already has this name.")
    return names


def create(db, raw, admin, now):
    collection = SkillCollection(id=uuid.uuid4().hex, names=_checked(db, raw), created_by=admin.id,
                                 created_at=now, updated_at=now)
    db.add(collection)
    db.commit()
    return describe(collection)


def rename(db, identifier, raw, now):
    collection = get(db, identifier)
    collection.names = _checked(db, raw, ignore=identifier)
    collection.updated_at = now
    db.commit()
    return describe(collection)


def delete(db, identifier):
    collection = get(db, identifier)
    db.query(PackageVersion).filter_by(collection_id=identifier).update({"collection_id": None}, synchronize_session=False)
    db.delete(collection)
    db.commit()
