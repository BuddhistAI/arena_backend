"""The resource directory, moderated suggestions and clearly separated funding intent."""
import os
import uuid
from fastapi import HTTPException
from sqlalchemy import func

from models.platform import ResourceSuggestion, FundingPledge, FundingSnapshot, AiRun
from models.user import User
from schemas.platform import safe_url
from service.platform_catalogue import fold, LANGUAGES
from service.resource_seed import CURATED_SOURCE


def _public_evidence(db, identifier):
    if not identifier:
        return None
    from service import platform_catalogue as catalogue, platform_access as access
    try:
        evaluation = catalogue.lookup(db, identifier, None)
    except HTTPException:
        return None
    if not access.results_visible(db, evaluation, None):
        return None
    description = catalogue.describe(db, evaluation, None)
    return {"evaluation_id": description["id"], "name": description["name"],
            "has_results": description["top_performing"] is not None, "relationship": "author_supplied_link"}


def lookup(db, identifier):
    """The entry with this public id: a slug or a UUID."""
    row = db.query(ResourceSuggestion).filter(ResourceSuggestion.slug == identifier).first()
    if row is None:
        try:
            row = db.get(ResourceSuggestion, uuid.UUID(identifier))
        except ValueError:
            pass
    if row is None:
        raise HTTPException(404, "Resource not found.")
    return row


def resource_read(row, *, review=False, db=None):
    item = {name: getattr(row, name) for name in ("name", "url", "category", "description", "languages", "tags", "contact", "license", "status", "created_at")}
    item.update(id=row.slug or str(row.id), links=row.links or [], source=row.source or "Community contribution")
    workflow = dict(row.workflow) if row.workflow else None
    evidence = _public_evidence(db, workflow.get("evaluation_id")) if db is not None and workflow else None
    if workflow and not review and evidence is None:
        workflow["evaluation_id"] = None
    item.update(workflow=workflow, evidence=evidence)
    if review:
        item.update(review_note=row.review_note, reviewed_at=row.reviewed_at)
    return item


def _directory(db, *statuses):
    """Curated entries, then community ones, each by name."""
    rows = db.query(ResourceSuggestion).filter(ResourceSuggestion.status.in_(statuses)).all()
    return sorted(rows, key=lambda row: (row.source is None, fold(row.name), str(row.id)))


def resources(db, category=None, q=None, language=None, tag=None):
    items = [resource_read(row, db=db) for row in _directory(db, "accepted")]
    terms = fold(q).split()
    language_aliases = {fold(item["label"]): fold(item["code"]) for item in LANGUAGES}
    def language_key(value):
        return language_aliases.get(fold(value), fold(value))
    def matches(item):
        workflow = item.get("workflow") or {}
        searchable = [item["name"], item["description"], *item["languages"], *item["tags"], workflow.get("task", ""), *workflow.get("model_ids", []), *workflow.get("steps", [])]
        text = fold(" ".join(searchable))
        languages = item["languages"] + [workflow.get("input_language", ""), workflow.get("output_language", "")]
        return ((not category or category == "all" or item["category"] == category)
                and all(term in text for term in terms)
                and (not language or language_key(language) in {language_key(value) for value in languages})
                and (not tag or fold(tag) in {fold(value) for value in item["tags"]}))
    filtered = [item for item in items if matches(item)]
    return {"items": filtered, "total": len(filtered)}


def suggest(db, body, user, now):
    duplicate = db.query(ResourceSuggestion).filter(ResourceSuggestion.user_id == user.id, ResourceSuggestion.status.in_(["pending", "accepted"]))
    duplicate = duplicate.filter(ResourceSuggestion.category == "workflows", func.lower(ResourceSuggestion.name) == body.name.lower()) if body.category == "workflows" else duplicate.filter(ResourceSuggestion.url == body.url)
    if duplicate.first():
        raise HTTPException(409, "You already suggested this resource; it is awaiting review or listed.")
    if body.workflow and body.workflow.evaluation_id:
        from service import platform_catalogue as catalogue
        catalogue.lookup(db, body.workflow.evaluation_id, user)
    row = ResourceSuggestion(**body.model_dump(), user_id=user.id, status="pending", created_at=now)
    db.add(row)
    db.commit()
    return resource_read(row, review=True, db=db)


def review_resource(db, row, review, admin, now):
    db.refresh(row, with_for_update=True)
    if row.status != "pending":
        raise HTTPException(409, "This suggestion was already reviewed.")
    if review.decision == "accepted" and row.workflow and row.workflow.get("evaluation_id") and _public_evidence(db, row.workflow["evaluation_id"]) is None:
        raise HTTPException(422, "A workflow's evaluation link must expose public results before the workflow can be published. Its private instructions are never copied automatically.")
    row.status, row.review_note, row.reviewed_by, row.reviewed_at = review.decision, review.note, admin.id, now
    db.commit()
    return resource_read(row, review=True, db=db)


def _managed_read(row, names, db):
    return {**resource_read(row, review=True, db=db), "updated_at": row.updated_at, "updated_by": names.get(row.updated_by)}


def _editor_names(db, rows):
    users = db.query(User).filter(User.id.in_({row.updated_by for row in rows if row.updated_by})).all()
    return {user.id: " ".join(filter(None, (user.first_name, user.last_name))) or user.username for user in users}


def _saved(db, row, admin, now):
    row.updated_by, row.updated_at = admin.id, now
    db.commit()
    return _managed_read(row, _editor_names(db, [row]), db)


def managed(db):
    rows = _directory(db, "accepted", "archived")
    names = _editor_names(db, rows)
    return {"items": [_managed_read(row, names, db) for row in rows], "total": len(rows)}


def _require_public_evidence(db, workflow):
    if workflow and workflow.get("evaluation_id") and _public_evidence(db, workflow["evaluation_id"]) is None:
        raise HTTPException(422, "The linked evaluation must have public results. Remove the evaluation link or make its results public.")


def publish(db, body, admin, now):
    """An admin's own entry: listed at once, without review."""
    values = body.model_dump()
    _require_public_evidence(db, values["workflow"])
    values["links"] = values["links"] or []
    row = ResourceSuggestion(**values, user_id=admin.id, source=CURATED_SOURCE, status="accepted", created_at=now)
    db.add(row)
    return _saved(db, row, admin, now)


def edit(db, row, body, admin, now):
    """Replace an entry's content; its id, source and status stay."""
    db.refresh(row, with_for_update=True)
    if row.status == "rejected":
        raise HTTPException(409, "This suggestion was declined and can no longer be edited.")
    values = body.model_dump()
    # An unchanged link may have become private since; it is hidden from the
    # public entry, and must not stop an admin from fixing something else.
    if (values["workflow"] or {}).get("evaluation_id") != (row.workflow or {}).get("evaluation_id"):
        _require_public_evidence(db, values["workflow"])
    if values["links"] is None:
        del values["links"]
    for name, value in values.items():
        setattr(row, name, value)
    return _saved(db, row, admin, now)


def set_status(db, row, status, admin, now):
    """Archive a listed entry, or restore an archived one."""
    db.refresh(row, with_for_update=True)
    if row.status not in ("accepted", "archived"):
        raise HTTPException(409, "Only a listed resource can be archived or restored. Review this suggestion first.")
    row.status = status
    return _saved(db, row, admin, now)


def support(db, now):
    row = db.query(FundingSnapshot).order_by(FundingSnapshot.updated_at.desc()).first()
    expired = row and row.reset_at and row.reset_at <= now
    budget = dict(remaining_usd=None, spent_usd=None, reset_at=None, updated_at=None, source=None)
    if row:
        budget.update(remaining_usd=None if expired else row.remaining_usd, spent_usd=None if expired else row.spent_usd,
                      reset_at=row.reset_at, updated_at=row.updated_at, source=row.source)
    budget["status"] = "expired" if expired else "reported" if row else "unknown"
    budget["note"] = "A dated operator-reported balance, not a live provider balance. Pledges are not included."
    funding_url = os.getenv("PLATFORM_FUNDING_URL") or None
    try:
        funding_url = safe_url(funding_url)
    except ValueError:
        funding_url = None
    return {
        "partners": [
            {"name": "Italian Buddhist Union", "role": "Platform development and inference support", "monthly_commitment_usd": None, "source": "Support reported by the project owner; amount not published."},
            {"name": "Buddha Educational Foundation", "role": "Funding for tests of AI in Chinese", "monthly_commitment_usd": None, "source": "Support reported by the project owner; amount not published."},
            {"name": "Khyentse Foundation", "role": "Testing credit on OpenRouter", "monthly_commitment_usd": 100, "source": "Commitment reported by the project owner; this is not a remaining balance."},
        ],
        "budget": budget, "funding_url": funding_url,
        "pledge_notice": "Pledges record an offer to help. They do not collect money or credit inference funds.",
    }


def pledge(db, body, user, now):
    row = FundingPledge(**body.model_dump(), user_id=user.id, created_at=now)
    db.add(row)
    db.commit()
    return {"id": str(row.id), "status": "recorded", "amount_usd": row.amount_usd,
            "frequency": row.frequency, "created_at": row.created_at,
            "message": "Your offer is recorded. No payment has been taken and no inference credit has been added."}


def record_budget(db, body, admin, now):
    values = body.model_dump()
    if values.get("reset_at") and values["reset_at"].tzinfo:
        import datetime
        values["reset_at"] = values["reset_at"].astimezone(datetime.timezone.utc).replace(tzinfo=None)
    if values.get("reset_at") and values["reset_at"] <= now:
        raise HTTPException(422, "The next reset must be in the future.")
    db.add(FundingSnapshot(**values, updated_by=admin.id, updated_at=now))
    db.commit()
    return support(db, now)
