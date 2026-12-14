"""Import reviewed study material as drafts for an existing, explicit owner.

No account is invented; publishing and paid runs remain separate operations.
The manifest is {"study_id":"stable-id", "evaluations":[<EvaluationCreate>,...]}.
Questions are UTF-8 JSONL with id, input, reference and optional metadata.
Repeated imports with the same owner/study_id/name reuse the original draft;
changed material is rejected instead of silently overwriting earlier evidence.
"""
import argparse
import hashlib
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
IMPORT_NAMESPACE = uuid.UUID("1033487a-0679-44a0-a315-2b726c5ffefa")


def import_study(db, owner_id, manifest, raw_cases, *, accept_cases=False):
    from fastapi import HTTPException
    from models import User
    from models.platform import CaseContribution, DatasetVersion, Evaluation
    from ports.clock import utc_now
    from schemas.platform import EvaluationCreate
    from service.platform_evaluations import parse_cases

    owner = db.get(User, owner_id)
    if owner is None:
        raise ValueError("--owner-id must identify an existing registered account in this database. Sign in first; no account was created.")
    if not isinstance(manifest, dict):
        raise ValueError("The manifest must be a JSON object.")
    study_id = manifest.get("study_id")
    if not isinstance(study_id, str) or not 1 <= len(study_id) <= 100:
        raise ValueError("The manifest needs a stable study_id of 1–100 characters.")
    specs = manifest.get("evaluations")
    if not isinstance(specs, list) or not 1 <= len(specs) <= 20:
        raise ValueError("The manifest needs between 1 and 20 evaluation definitions.")
    bodies = [EvaluationCreate.model_validate(spec) for spec in specs]
    if len({body.name for body in bodies}) != len(bodies):
        raise ValueError("Evaluation names must be distinct within an imported study.")
    if any("script" in body.methods for body in bodies):
        raise ValueError("This importer creates human/AI study drafts. Configure script datasets through Studio's validated benchmark upload.")
    try:
        cases = parse_cases(raw_cases, "cases.jsonl", voting=True)
    except HTTPException as error:
        raise ValueError(str(error.detail)) from None
    if any(body.reference_mode == "reference" for body in bodies) and any(not case.get("reference") for case in cases):
        raise ValueError("Reference-mode evaluations require a human reference answer for every question.")
    digest = hashlib.sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    created, now = [], utc_now()
    for body in bodies:
        identifier = uuid.uuid5(IMPORT_NAMESPACE, f"{owner_id}:{study_id}:{body.name}")
        existing = db.get(Evaluation, identifier)
        values = body.model_dump(exclude={"budget_usd"})
        if existing:
            original = db.query(CaseContribution).filter(CaseContribution.evaluation_id == identifier).order_by(CaseContribution.created_at).first()
            if original is None or original.cases != cases or any(getattr(existing, key) != value for key, value in values.items() if not (key == "prompt" and body.skill_url)):
                raise ValueError("A prior import exists with different settings or cases. Use a new study_id to preserve the earlier study.")
            created.append({"id": str(existing.id), "name": existing.name, "status": existing.status, "reused": True})
            continue
        evaluation = Evaluation(id=identifier, owner_id=owner_id, status="draft", dataset_version=1 if accept_cases else 0,
                                created_at=now, updated_at=now, **values)
        db.add(evaluation)
        db.flush()
        contribution = CaseContribution(evaluation_id=identifier, user_id=owner_id, filename="cases.jsonl",
            note=f"Imported study {study_id}; normalized dataset SHA-256 {digest}.", cases=cases,
            status="accepted" if accept_cases else "pending", created_at=now)
        if accept_cases:
            contribution.reviewed_by, contribution.reviewed_at = owner_id, now
            contribution.review_note = "Accepted through the explicit operator --accept-cases import option."
            contribution.dataset_version = 1
            db.add(DatasetVersion(evaluation_id=identifier, version=1, cases=cases, created_by=owner_id, created_at=now))
        db.add(contribution)
        created.append({"id": str(identifier), "name": evaluation.name, "status": "draft", "reused": False})
    db.commit()
    return {"study_id": study_id, "dataset_sha256": digest, "question_count": len(cases), "evaluations": created,
            "next_step": "Review cases and publish each evaluation in Studio. AI runs require a separate budgeted request."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-id", required=True, help="Existing account id; never a newly invented Auth0 identity.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--accept-cases", action="store_true", help="Record these cases as reviewed by the named owner; otherwise they remain pending.")
    options = parser.parse_args()
    from database import SessionLocal
    try:
        manifest = json.loads(options.manifest.read_text(encoding="utf-8"))
        with SessionLocal() as db:
            result = import_study(db, options.owner_id, manifest, options.cases.read_bytes(), accept_cases=options.accept_cases)
    except (ValueError, OSError) as error:
        parser.exit(2, f"Import failed: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
