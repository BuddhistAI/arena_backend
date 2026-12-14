"""Portable real evidence keeps IDs/ownership, never launches replacement calls."""
import copy
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_platform import provider, draft, publish, cases, queue_run, drain_ai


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
