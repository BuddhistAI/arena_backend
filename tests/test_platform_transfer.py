"""Portable real evidence keeps IDs/ownership, never launches replacement calls."""
import copy
import hashlib
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from test_platform import provider, draft, publish, cases, contribute, accept, queue_run, drain_ai, MODELS


@contextmanager
def target_database(source, *account_ids):
    import database
    from models import User
    engine = create_engine("sqlite://")
    database.Base.metadata.create_all(engine)
    try:
        with sessionmaker(bind=engine)() as target:
            for identifier in set(account_ids):
                user = source.get(User, identifier)
                target.add(User(**{column.name: getattr(user, column.name) for column in User.__table__.columns}))
            target.commit()
            yield target
    finally:
        engine.dispose()


def resign(bundle):
    """These are deliberately altered operator bundles, not broken checksums."""
    from scripts.transfer_platform_study import _canonical
    bundle["sha256"] = hashlib.sha256(_canonical({key: value for key, value in bundle.items() if key != "sha256"})).hexdigest()
    return bundle


def test_finished_study_round_trips_with_paired_cache_and_is_idempotent(client, user_headers, provider, clock, db):
    import database
    from models import User
    from models.platform import Evaluation, AiRun, AiAnswer, AiComparison
    from scripts.transfer_platform_study import export_study, import_study
    first = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    second = publish(client, user_headers, draft(client, user_headers, methods=["ai"], name="Reference condition", reference_mode="reference"))
    cases(client, user_headers, first)
    cases(client, user_headers, second)
    blind = queue_run(client, user_headers, first, generate_all_answers=True)
    drain_ai(provider, clock)
    reference = queue_run(client, user_headers, second, source_run_id=blind["id"], generate_all_answers=True)
    drain_ai(provider, clock)
    owner_id = user_headers["Authorization"].removeprefix("Bearer ")
    bundle = export_study(db, owner_id, [second["id"]])
    assert set(bundle["evaluation_ids"]) == {first["id"], second["id"]}  # Source dependency included.
    original_calls = len(provider.calls)
    engine = create_engine("sqlite://")
    database.Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as target:
        with pytest.raises(ValueError, match="registered account"):
            import_study(target, owner_id, bundle)
        original_owner = db.get(User, owner_id)
        target.add(User(**{column.name: getattr(original_owner, column.name) for column in User.__table__.columns}))
        target.commit()
        result = import_study(target, owner_id, bundle)
        assert result["rows_created"] > 0 and result["inference_calls"] == 0
        assert target.query(Evaluation).count() == target.query(AiRun).count() == 2
        assert target.query(AiAnswer).count() == 4 and target.query(AiComparison).count() == 4
        assert target.get(AiRun, uuid.UUID(reference["id"])).source_run_id == uuid.UUID(blind["id"])
        assert export_study(target, owner_id, [second["id"]])["sha256"] == bundle["sha256"]
        repeated = import_study(target, owner_id, bundle)
        assert repeated["rows_created"] == 0 and repeated["rows_reused"] == result["rows_created"]
        damaged = copy.deepcopy(bundle)
        damaged["tables"]["platform_ai_answer"][0]["output"] = "Altered after export"
        with pytest.raises(ValueError, match="checksum"):
            import_study(target, owner_id, damaged)
        assert target.query(AiAnswer).count() == 4
    assert len(provider.calls) == original_calls


def test_active_study_cannot_be_exported_as_finished_evidence(client, user_headers, provider, db):
    from scripts.transfer_platform_study import export_study
    evaluation = publish(client, user_headers, draft(client, user_headers, methods=["ai"]))
    cases(client, user_headers, evaluation)
    queue_run(client, user_headers, evaluation)
    owner_id = user_headers["Authorization"].removeprefix("Bearer ")
    with pytest.raises(ValueError, match="active runs"):
        export_study(db, owner_id, [evaluation["id"]])
    configuration = export_study(db, owner_id, [evaluation["id"]], include_runs=False)
    assert configuration["evidence_scope"] == "configuration"
    assert configuration["tables"]["platform_ai_run"] == []
    assert configuration["tables"]["platform_ai_answer"] == []


def test_configuration_then_failed_blind_and_reference_evidence_is_append_only(client, user_headers, provider, clock, db, make_user, headers_for):
    from models import User
    from models.platform import Evaluation, CaseContribution, AiRun, AiAnswer, AiComparison
    from scripts.transfer_platform_study import export_study, import_study, _row
    from service.platform_access import visible, results_visible, materials_visible, member

    owner = user_headers["Authorization"].removeprefix("Bearer ")
    contributor = make_user(name="study-specialist")
    first = publish(client, user_headers, draft(client, user_headers, participant_access="team", result_visibility="team"))
    second = publish(client, user_headers, draft(client, user_headers, methods=["ai"], name="Reference condition", reference_mode="reference", participant_access="team", result_visibility="team"))
    assert client.post(f"/platform/evaluations/{first['id']}/members", json={"username_or_email": contributor.username}, headers=user_headers).status_code == 201
    submitted = contribute(client, headers_for(contributor), first,
        {"id": "q1", "input": "Explain the two truths.", "reference": "A private reference answer."},
        {"id": "q2", "input": "How does dependent origination relate to emptiness?", "reference": "A second private reference."})
    accept(client, user_headers, submitted)
    cases(client, user_headers, second)

    provider.script(MODELS[0], fail="Synthetic provider failure")
    failed = queue_run(client, user_headers, first, generate_all_answers=True)
    drain_ai(provider, clock)
    assert client.get(f"/platform/runs/{failed['id']}", headers=user_headers).json()["status"] == "failed"
    provider.script(MODELS[0], output="A carefully qualified Buddhist answer.")
    configuration = export_study(db, owner, [first["id"], second["id"]], include_runs=False)

    with target_database(db, owner, contributor.id) as target:
        initial = import_study(target, owner, configuration)
        assert initial["rows_created"] > 0 and target.query(AiRun).count() == 0
        assert target.query(AiAnswer).count() == target.query(AiComparison).count() == 0
        blind = queue_run(client, user_headers, first, generate_all_answers=True)
        drain_ai(provider, clock)
        reference = queue_run(client, user_headers, second, source_run_id=blind["id"], generate_all_answers=True)
        drain_ai(provider, clock)
        full = export_study(db, owner, [second["id"]])
        calls_before_import = len(provider.calls)
        assert set(full["evaluation_ids"]) == {first["id"], second["id"]}
        assert {row["id"] for row in full["tables"]["platform_ai_run"]} == {failed["id"], blind["id"], reference["id"]}

        result = import_study(target, owner, full)
        assert result["rows_created"] > 0 and result["rows_reused"] == initial["rows_created"]
        assert result["inference_calls"] == 0 and len(provider.calls) == calls_before_import
        assert target.query(AiRun).count() == 3
        assert target.query(AiAnswer).count() == len(full["tables"]["platform_ai_answer"])
        assert target.query(AiComparison).count() == len(full["tables"]["platform_ai_comparison"])
        imported_failed = target.get(AiRun, uuid.UUID(failed["id"]))
        assert _row(imported_failed) == next(row for row in full["tables"]["platform_ai_run"] if row["id"] == failed["id"])
        imported_blind = target.get(AiRun, uuid.UUID(blind["id"]))
        imported_reference = target.get(AiRun, uuid.UUID(reference["id"]))
        assert imported_reference.source_run_id == imported_blind.id
        assert imported_reference.answer_content_hash == imported_blind.answer_content_hash
        assert imported_reference.pairings == imported_blind.pairings
        assert export_study(target, owner, full["evaluation_ids"], include_runs=False)["sha256"] == configuration["sha256"]
        assert export_study(target, owner, [second["id"]])["sha256"] == full["sha256"]
        assert target.get(CaseContribution, uuid.UUID(submitted["id"])).user_id == contributor.id
        imported_evaluation = target.get(Evaluation, uuid.UUID(first["id"]))
        assert imported_evaluation.owner_id == owner
        assert member(target, imported_evaluation, target.get(User, contributor.id))
        assert not visible(target, imported_evaluation, None)
        assert not results_visible(target, imported_evaluation, None)
        assert not materials_visible(target, imported_evaluation, None)
        repeated = import_study(target, owner, full)
        assert repeated["rows_created"] == 0
        assert repeated["rows_reused"] == sum(len(rows) for rows in full["tables"].values())
        assert len(provider.calls) == calls_before_import


@pytest.fixture
def separate_studies(client, user_headers, provider, clock, db, make_user, headers_for):
    from scripts.transfer_platform_study import export_study
    owner = user_headers["Authorization"].removeprefix("Bearer ")
    other = make_user(name="unrelated-study-owner")
    evaluation = publish(client, user_headers, draft(client, user_headers, participant_access="team", result_visibility="team"))
    assert client.post(f"/platform/evaluations/{evaluation['id']}/members", json={"username_or_email": other.username}, headers=user_headers).status_code == 201
    cases(client, user_headers, evaluation)
    queue_run(client, user_headers, evaluation, generate_all_answers=True)
    drain_ai(provider, clock)
    foreign = publish(client, headers_for(other), draft(client, headers_for(other), name="An unrelated destination study"))
    cases(client, headers_for(other), foreign)
    accept(client, headers_for(other), contribute(client, headers_for(other), foreign, {"id": "q3", "input": "An unrelated question."}))
    foreign_run = queue_run(client, headers_for(other), foreign, generate_all_answers=True)
    drain_ai(provider, clock)
    return {
        "owner": owner, "other": other.id, "bundle": export_study(db, owner, [evaluation["id"]]),
        "foreign_bundle": export_study(db, other.id, [foreign["id"]]),
        "evaluation": foreign["id"], "arena": foreign["arena_id"], "run": foreign_run["id"],
    }


@pytest.mark.parametrize("table,column,target_kind", [
    ("platform_evaluation", "parent_id", "evaluation"),
    ("platform_evaluation", "arena_id", "arena"),
    ("arena_model_pool", "arena_challenge_id", "arena"),
    ("arena_question", "arena_challenge_id", "arena"),
    ("arena_challenge_evaluator", "arena_challenge_id", "arena"),
    ("platform_evaluation_member", "evaluation_id", "evaluation"),
    ("platform_dataset_version", "evaluation_id", "evaluation"),
    ("platform_case_contribution", "evaluation_id", "evaluation"),
    ("platform_ai_run", "evaluation_id", "evaluation"),
    ("platform_ai_run", "source_run_id", "run"),
    ("platform_ai_answer", "run_id", "run"),
    ("platform_ai_comparison", "run_id", "run"),
    ("platform_evaluation", "dataset_version", "version"),
    ("platform_case_contribution", "dataset_version", "version"),
    ("platform_ai_run", "dataset_version", "version"),
])
def test_foreign_destination_relationships_are_rejected_before_any_write(db, separate_studies, table, column, target_kind):
    from scripts.transfer_platform_study import export_study, import_study
    study = separate_studies
    tampered = copy.deepcopy(study["bundle"])
    tampered["tables"][table][0][column] = 2 if target_kind == "version" else study[target_kind]
    resign(tampered)
    with target_database(db, study["owner"], study["other"]) as target:
        import_study(target, study["other"], study["foreign_bundle"])
        writes = []
        def record_write(_connection, _cursor, statement, _parameters, _context, _many):
            if statement.lstrip().split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
                writes.append(statement)
        event.listen(target.bind, "before_cursor_execute", record_write)
        try:
            with pytest.raises(ValueError, match="outside this study bundle"):
                import_study(target, study["owner"], tampered)
            assert writes == []
            assert export_study(target, study["other"], [study["evaluation"]])["sha256"] == study["foreign_bundle"]["sha256"]
        finally:
            event.remove(target.bind, "before_cursor_execute", record_write)


def test_unscoped_arena_and_dependency_cycles_are_rejected_before_any_write(db, separate_studies):
    from scripts.transfer_platform_study import import_study
    study = separate_studies
    orphan = copy.deepcopy(study["bundle"])
    orphan["tables"]["arena_challenge"].extend(study["foreign_bundle"]["tables"]["arena_challenge"])
    cycle = copy.deepcopy(study["bundle"])
    cycle["tables"]["platform_ai_run"][0]["source_run_id"] = cycle["tables"]["platform_ai_run"][0]["id"]
    with target_database(db, study["owner"], study["other"]) as target:
        with pytest.raises(ValueError, match="Every bundled arena"):
            import_study(target, study["owner"], resign(orphan))
        with pytest.raises(ValueError, match="dependency cycle"):
            import_study(target, study["owner"], resign(cycle))
        from models import ArenaModel
        assert target.query(ArenaModel).count() == 0


def test_existing_global_model_identity_keeps_its_local_metadata(db, separate_studies):
    from models import ArenaModel
    from scripts.transfer_platform_study import import_study
    study = separate_studies
    bundle = copy.deepcopy(study["bundle"])
    model = bundle["tables"]["arena_model"][0]
    model["added_by"] = "source-only-original-model-author"
    resign(bundle)
    with target_database(db, study["owner"], study["other"]) as target:
        import_study(target, study["other"], study["foreign_bundle"])
        existing = target.get(ArenaModel, model["id"])
        existing.display_name = "Locally maintained model name"
        original_author = existing.added_by
        target.commit()
        import_study(target, study["owner"], bundle)
        assert target.get(ArenaModel, model["id"]).display_name == "Locally maintained model name"
        assert target.get(ArenaModel, model["id"]).added_by == original_author
