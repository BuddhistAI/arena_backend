"""Read and save a person's scholarly background.

Only they read and change their own. Others see it only once they share it
(``public``), and then never their votes: those stay anonymous.
"""
from models.scholar import ScholarEducation, ScholarProfile
from schemas.scholar import ScholarBackground

EMPTY = ScholarBackground().model_dump()


def read(db, user_id):
    """The background ``user_id`` saved, or an empty one."""
    profile = db.get(ScholarProfile, user_id)
    if profile is None:
        return dict(EMPTY)
    schools = (db.query(ScholarEducation).filter(ScholarEducation.user_id == user_id)
               .order_by(ScholarEducation.position).all())
    return dict(
        background=profile.background,
        title=profile.title,
        education=[dict(institution_type=s.institution_type, name=s.name, tradition=s.tradition, degree=s.degree)
                   for s in schools],
        languages=list(profile.languages or []),
        expertise=list(profile.expertise or []),
        public=bool(profile.public),
    )


def save(db, user_id, body: ScholarBackground, now):
    """Replace ``user_id``'s background with ``body``."""
    profile = db.get(ScholarProfile, user_id) or ScholarProfile(user_id=user_id)
    profile.background = body.background
    profile.title = body.title
    profile.languages = [item.model_dump() for item in body.languages]
    profile.expertise = list(body.expertise)
    profile.public = body.public
    profile.updated_at = now
    db.add(profile)
    db.query(ScholarEducation).filter(ScholarEducation.user_id == user_id).delete()
    for position, school in enumerate(body.education):
        db.add(ScholarEducation(user_id=user_id, position=position, **school.model_dump()))
    db.commit()
    return read(db, user_id)


def shared(db, user_ids):
    """``{user_id: background}`` for those of ``user_ids`` who share theirs
    and have filled something in."""
    ids = list(set(user_ids))
    if not ids:
        return {}
    rows = db.query(ScholarProfile.user_id).filter(ScholarProfile.user_id.in_(ids), ScholarProfile.public.is_(True))
    result = {}
    for (user_id,) in rows:
        background = read(db, user_id)
        if any(background[field] for field in ("background", "title", "education", "languages", "expertise")):
            result[user_id] = background
    return result
