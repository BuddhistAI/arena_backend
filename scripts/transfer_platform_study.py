"""Transfer actual prompt-based study evidence without repeating inference.

Exports are private, checksummed JSON bundles. Import requires the same existing
owner account, checks every row and relationship, preserves IDs, and never
overwrites existing evidence. This is an operator command, not a public upload
endpoint. Script benchmarks, skill storage and already-voted human challenges
need separate storage/data migrations and are deliberately refused here.
"""
import argparse
import datetime
import enum
import hashlib
import json
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
FORMAT = "buddhist-ai-study-v1"
MAX_BYTES = 128 * 1024 * 1024


def _models():
    from models import ArenaModel, ArenaChallenge, ArenaModelPoolEntry, ArenaQuestion, ArenaChallengeEvaluator
    from models.platform import Evaluation, EvaluationMember, DatasetVersion, CaseContribution, AiRun, AiAnswer, AiComparison
    return {model.__tablename__: model for model in (ArenaModel, ArenaChallenge, ArenaModelPoolEntry, ArenaQuestion,
        ArenaChallengeEvaluator, Evaluation, EvaluationMember, DatasetVersion, CaseContribution, AiRun, AiAnswer, AiComparison)}


def _encode(value):
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    return value


# Added after bundles were first exported: one without them is still imported.
LATER_COLUMNS = {"arena_question": {"text_bo", "translation_started_at"}}
# Written in the target database after an import, so not evidence that differs.
LOCAL_COLUMNS = {"arena_question": {"text_en", "text_bo", "translated_by", "translation_error", "translation_started_at"}}


def _evidence(table, row):
    return {name: value for name, value in row.items() if name not in LOCAL_COLUMNS.get(table, ())}


def _row(value):
    return {column.name: _encode(getattr(value, column.name)) for column in value.__table__.columns}


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _owner(db, owner_id):
    from models import User
    if db.get(User, owner_id) is None:
        raise ValueError("The explicit owner must already be a registered account in this database. No user was created.")


def export_study(db, owner_id, identifiers, *, include_runs=True):
    from models import ArenaChallenge, ArenaModel, ArenaModelPoolEntry, ArenaQuestion, ArenaChallengeEvaluator, Battle
    from models.platform import Evaluation, EvaluationMember, DatasetVersion, CaseContribution, AiRun, AiAnswer, AiComparison
    _owner(db, owner_id)
    wanted = {uuid.UUID(str(identifier)) for identifier in identifiers}
    if not wanted:
        raise ValueError("Select at least one evaluation to export.")
    evaluations, pending = {}, set(wanted)
    while pending:
        identifier = pending.pop()
        evaluation = db.get(Evaluation, identifier)
        if evaluation is None or evaluation.owner_id != owner_id:
            raise ValueError("Every exported evaluation must exist and belong to the explicit owner.")
        if evaluation.configurations:
            raise ValueError("Versioned configurations require a full database and package transfer.")
        if evaluation.benchmark_id or "script" in evaluation.methods or evaluation.skill_url:
            raise ValueError("This bundle supports prompt-based human/AI evaluations; script and skill assets need a separate storage transfer.")
        evaluations[identifier] = evaluation
        dependencies = {evaluation.parent_id} if evaluation.parent_id else set()
        for run in (db.query(AiRun).filter(AiRun.evaluation_id == identifier) if include_runs else []):
            if run.status in ("queued", "running"):
                raise ValueError("Finish or cancel active runs before exporting a stable study snapshot.")
            if run.source_run_id:
                dependencies.add(db.get(AiRun, run.source_run_id).evaluation_id)
        pending.update(dependencies - evaluations.keys())
    ids = list(evaluations)
    arenas = [value.arena_id for value in evaluations.values() if value.arena_id]
    if db.query(Battle.id).filter(Battle.arena_challenge_id.in_(arenas)).first():
        raise ValueError("Human challenges with existing battles require a full account/vote migration. No partial bundle was exported.")
    runs = db.query(AiRun).filter(AiRun.evaluation_id.in_(ids)).all() if include_runs else []
    run_ids = [run.id for run in runs]
    pools = db.query(ArenaModelPoolEntry).filter(ArenaModelPoolEntry.arena_challenge_id.in_(arenas)).all()
    rows = {
        ArenaModel: db.query(ArenaModel).filter(ArenaModel.id.in_([entry.arena_model_id for entry in pools])).all(),
        ArenaChallenge: db.query(ArenaChallenge).filter(ArenaChallenge.id.in_(arenas)).all(),
        ArenaModelPoolEntry: pools,
        ArenaQuestion: db.query(ArenaQuestion).filter(ArenaQuestion.arena_challenge_id.in_(arenas)).all(),
        ArenaChallengeEvaluator: db.query(ArenaChallengeEvaluator).filter(ArenaChallengeEvaluator.arena_challenge_id.in_(arenas)).all(),
        Evaluation: list(evaluations.values()),
        EvaluationMember: db.query(EvaluationMember).filter(EvaluationMember.evaluation_id.in_(ids)).all(),
        DatasetVersion: db.query(DatasetVersion).filter(DatasetVersion.evaluation_id.in_(ids)).all(),
        CaseContribution: db.query(CaseContribution).filter(CaseContribution.evaluation_id.in_(ids)).all(),
        AiRun: runs,
        AiAnswer: db.query(AiAnswer).filter(AiAnswer.run_id.in_(run_ids)).all(),
        AiComparison: db.query(AiComparison).filter(AiComparison.run_id.in_(run_ids)).all(),
    }
    if any(arena.skill_source for arena in rows[ArenaChallenge]):
        raise ValueError("Imported skill snapshots need a separate object-storage transfer.")
    payload = {"format": FORMAT, "evidence_scope": "full" if include_runs else "configuration", "source_owner_id": owner_id, "evaluation_ids": sorted(str(value) for value in ids),
               "tables": {model.__tablename__: sorted([_row(row) for row in values], key=lambda value: _canonical(value)) for model, values in rows.items()}}
    payload["sha256"] = hashlib.sha256(_canonical(payload)).hexdigest()
    return payload


def _decode(column, value):
    from sqlalchemy import DateTime, Numeric
    if value is None:
        if not column.nullable:
            raise ValueError(f"Required field {column.name} is null.")
        return None
    if getattr(column.type, "as_uuid", False):
        return uuid.UUID(value)
    if isinstance(column.type, DateTime):
        date = datetime.datetime.fromisoformat(value)
        return date.astimezone(datetime.timezone.utc).replace(tzinfo=None) if date.tzinfo else date
    if isinstance(column.type, Numeric):
        number = Decimal(value)
        if not number.is_finite():
            raise ValueError("Money values must be finite.")
        return number
    if hasattr(column.type, "enum_class"):
        return column.type.enum_class(value)
    return value


def _ordered(rows, dependency):
    pending = list(rows)
    ids = {row["id"] for row in rows}
    done = set()
    while pending:
        ready = [row for row in pending if row.get(dependency) not in ids or row[dependency] in done]
        if not ready:
            raise ValueError("The bundle has a dependency cycle.")
        for row in ready:
            yield row
            done.add(row["id"])
            pending.remove(row)


def _bundle_graph(db, tables, models):
    """Validate a closed study graph before adding or flushing any target row.

    Accounts and global model identities may already exist independently. Every
    other relationship must resolve inside this exact bundle, even if a target
    database happens to contain a row with the requested id.
    """
    from models import User, ArenaModel, ArenaChallenge
    from models.platform import Evaluation, DatasetVersion, CaseContribution, AiRun

    decoded, primary_keys = {}, {}
    for table, model in models.items():
        rows = tables[table]
        if not isinstance(rows, list) or len(rows) > 100000:
            raise ValueError("Each bundle table must contain at most 100,000 rows.")
        columns = list(model.__table__.columns)
        expected = {column.name for column in columns}
        decoded[table], primary_keys[table] = [], set()
        for row in rows:
            later = LATER_COLUMNS.get(table, set())
            if not isinstance(row, dict) or not expected - later <= set(row) <= expected:
                raise ValueError(f"The {table} schema differs; use the same application revision for export and import.")
            values = {column.name: _decode(column, row.get(column.name)) for column in columns}
            identity = tuple(values[column.name] for column in model.__table__.primary_key)
            if identity in primary_keys[table]:
                raise ValueError(f"The bundle repeats a {table} identity.")
            primary_keys[table].add(identity)
            decoded[table].append(values)

    targets, users, existing_models = {}, {}, {}
    for table, model in models.items():
        for values in decoded[table]:
            if model is ArenaModel:
                # Reusing a global identity does not import its source metadata
                # or require that its original creator exists in this database.
                identifier = values["id"]
                if identifier not in existing_models:
                    existing_models[identifier] = db.get(ArenaModel, identifier) is not None
                if existing_models[identifier]:
                    continue
            for column in model.__table__.columns:
                value = values[column.name]
                if value is None:
                    continue
                for foreign_key in column.foreign_keys:
                    target = foreign_key.column
                    target_table = target.table.name
                    if target_table == User.__tablename__:
                        if value not in users:
                            users[value] = db.get(User, value) is not None
                        if not users[value]:
                            raise ValueError("An attributed author/team account is absent in the target database. No account was fabricated.")
                        continue
                    key = (target_table, target.name)
                    if key not in targets:
                        targets[key] = {row[target.name] for row in decoded.get(target_table, [])}
                    if value in targets[key]:
                        continue
                    if target_table == ArenaModel.__tablename__:
                        if value not in existing_models:
                            existing_models[value] = db.get(ArenaModel, value) is not None
                        if existing_models[value]:
                            continue
                    raise ValueError(f"The {table}.{column.name} relationship points outside this study bundle.")

    evaluations = decoded[Evaluation.__tablename__]
    arena_ids = {row["id"] for row in decoded[ArenaChallenge.__tablename__]}
    if arena_ids != {row["arena_id"] for row in evaluations if row["arena_id"] is not None}:
        raise ValueError("Every bundled arena must belong to a bundled evaluation.")
    if any(row["skill_source"] for row in decoded[ArenaChallenge.__tablename__]):
        raise ValueError("Imported skill snapshots need a separate object-storage transfer.")

    versions = {(row["evaluation_id"], row["version"]) for row in decoded[DatasetVersion.__tablename__]}
    if len(versions) != len(decoded[DatasetVersion.__tablename__]):
        raise ValueError("The bundle repeats an evaluation dataset version.")

    def version_reference(evaluation_id, version, label, *, allow_zero=False):
        if version is None or (allow_zero and version == 0):
            return
        if (evaluation_id, version) not in versions:
            raise ValueError(f"The {label} dataset version points outside this study bundle.")

    for row in evaluations:
        version_reference(row["id"], row["dataset_version"], "evaluation", allow_zero=True)
        version_reference(row["parent_id"], row["source_dataset_version"], "parent evaluation")
    for row in decoded[AiRun.__tablename__]:
        # Runs of legacy arena questions legitimately have no versioned dataset.
        version_reference(row["evaluation_id"], row["dataset_version"], "AI run", allow_zero=True)
    for row in decoded[CaseContribution.__tablename__]:
        version_reference(row["evaluation_id"], row["dataset_version"], "case contribution")

    # Detect cycles now, rather than after earlier table inserts have been flushed.
    list(_ordered(tables[Evaluation.__tablename__], "parent_id"))
    list(_ordered(tables[AiRun.__tablename__], "source_run_id"))
    return decoded


def import_study(db, owner_id, bundle):
    from models import ArenaModel
    from models.platform import Evaluation, AiRun
    _owner(db, owner_id)
    if not isinstance(bundle, dict) or bundle.get("format") != FORMAT or bundle.get("source_owner_id") != owner_id:
        raise ValueError("Bundle format or verified owner does not match. Ownership cannot be silently reassigned.")
    checksum = bundle.get("sha256")
    payload = {key: value for key, value in bundle.items() if key != "sha256"}
    if not isinstance(checksum, str) or hashlib.sha256(_canonical(payload)).hexdigest() != checksum:
        raise ValueError("The study bundle checksum does not match its contents.")
    models = _models()
    tables = bundle.get("tables")
    if not isinstance(tables, dict) or set(tables) != set(models):
        raise ValueError("The bundle table set does not match this supported study format.")
    decoded = _bundle_graph(db, tables, models)
    source_evaluations = tables[Evaluation.__tablename__]
    if not source_evaluations or sorted(row["id"] for row in source_evaluations) != sorted(bundle.get("evaluation_ids", [])):
        raise ValueError("The evaluation manifest does not match the evidence.")
    if any(row["owner_id"] != owner_id or row["benchmark_id"] or "script" in row["methods"] or row["skill_url"] or row["configurations"] for row in source_evaluations):
        raise ValueError("This bundle contains unsupported evaluation ownership or storage dependencies.")
    if any(row["status"] in ("queued", "running") for row in tables[AiRun.__tablename__]):
        raise ValueError("A transfer may not create queued or running paid work.")
    if bundle.get("evidence_scope") not in ("full", "configuration"):
        raise ValueError("The bundle must identify full evidence or configuration-only scope.")
    if bundle["evidence_scope"] == "configuration" and any(tables[table] for table in ("platform_ai_run", "platform_ai_answer", "platform_ai_comparison")):
        raise ValueError("A configuration-only bundle cannot include AI results.")
    created, reused = 0, 0
    try:
        for table, model in models.items():
            rows = tables[table]
            by_identity = {
                tuple(values[column.name] for column in model.__table__.primary_key): values
                for values in decoded[table]
            }
            dependency = "parent_id" if model is Evaluation else "source_run_id" if model is AiRun else None
            ordered = _ordered(rows, dependency) if dependency else rows
            for row in ordered:
                identity = tuple(_decode(column, row[column.name]) for column in model.__table__.primary_key)
                values = by_identity[identity]
                existing = db.get(model, identity[0] if len(identity) == 1 else identity)
                if existing is not None:
                    # Model identity is shared across studies; its current
                    # display name/creator never gets overwritten by import.
                    if model is not ArenaModel and _canonical(_evidence(table, _row(existing))) != _canonical(_evidence(table, row)):
                        raise ValueError(f"An existing {table} row differs. Import will not overwrite published or local evidence.")
                    reused += 1
                    continue
                db.add(model(**values))
                created += 1
                if dependency:
                    db.flush()
            db.flush()
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"bundle_sha256": checksum, "evaluation_ids": bundle["evaluation_ids"], "rows_created": created, "rows_reused": reused,
            "inference_calls": 0, "status": "imported"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("--owner-id", required=True)
    export.add_argument("--evaluation-id", action="append", required=True)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--metadata-only", action="store_true", help="Explicitly transfer evaluation configuration/cases without runs or results, even while a private study is active.")
    load = commands.add_parser("import")
    load.add_argument("--owner-id", required=True)
    load.add_argument("--bundle", type=Path, required=True)
    options = parser.parse_args()
    from database import SessionLocal
    from sqlalchemy.exc import SQLAlchemyError
    try:
        with SessionLocal() as db:
            if options.command == "export":
                bundle = export_study(db, options.owner_id, options.evaluation_id, include_runs=not options.metadata_only)
                content = _canonical(bundle)
                if len(content) > MAX_BYTES:
                    raise ValueError("The study bundle exceeds the 128 MB transfer limit.")
                descriptor = os.open(options.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as file:
                    file.write(content)
                print(json.dumps({"status": "exported", "evaluation_ids": bundle["evaluation_ids"], "bundle_sha256": bundle["sha256"], "object_sha256": hashlib.sha256(content).hexdigest()}))
            else:
                if options.bundle.stat().st_size > MAX_BYTES:
                    raise ValueError("The study bundle exceeds the 128 MB transfer limit.")
                result = import_study(db, options.owner_id, json.loads(options.bundle.read_text(encoding="utf-8")))
                print(json.dumps(result))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, f"Study transfer failed: {error}\n")
    except SQLAlchemyError:
        parser.exit(2, "The database rejected this study transfer; no partial import was committed. Check schema revision and account dependencies.\n")


if __name__ == "__main__":
    main()
