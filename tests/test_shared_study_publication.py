"""The owner's one-time public release is explicit, narrow and idempotent."""
import importlib.util
from pathlib import Path
import uuid

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest

from models import ArenaChallenge
from models.arena_challenge import ArenaChallengeAccess, ArenaChallengeStatus, ArenaChallengeType
from models.platform import DatasetVersion, Evaluation


def release_module():
    path = Path(__file__).resolve().parents[1] / "alembic/versions/d0f4b6a8c2e5_publish_initial_knowledge_studies.py"
    spec = importlib.util.spec_from_file_location("publish_initial_studies", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed(db, make_user, clock):
    owner = make_user(name="ngawangtrinley")
    rows = []
    for identifier, method in release_module().STUDIES.items():
        arena = ArenaChallenge(id=uuid.uuid4(), name="Knowledge test", type=ArenaChallengeType.QUESTION_ANSWER,
            source_language="en", target_language="en", prompt="Retain original instructions",
            status=ArenaChallengeStatus.LIVE, access=ArenaChallengeAccess.EVALUATORS,
            created_by=owner.id, created_at=clock())
        db.add(arena)
        db.flush()
        evaluation = Evaluation(id=uuid.UUID(identifier), owner_id=owner.id, name="Initial knowledge study",
            description="Original description", task="question_answer", input_language="en", output_language="en",
            tags=["Madhyamaka"], methods=[method], participant_access="team", result_visibility="team",
            status="published", arena_id=arena.id, dataset_version=1, model_ids=["model/a", "model/b"],
            judge_model_ids=["judge/c"] if method == "ai" else [], created_at=clock(), updated_at=clock())
        db.add(evaluation)
        db.flush()
        db.add(DatasetVersion(evaluation_id=evaluation.id, version=1,
            cases=[{"id": "q1", "input": "Synthetic question", "reference": "Preserve original answer"}],
            created_by=owner.id, created_at=clock()))
        rows.append(evaluation)
    unrelated = Evaluation(owner_id=owner.id, name="Unrelated evaluation", task="question_answer",
        input_language="en", output_language="en", methods=["human"], participant_access="team",
        result_visibility="team", status="published")
    db.add(unrelated)
    db.commit()
    return rows, unrelated


def upgrade(db):
    with Operations.context(MigrationContext.configure(db.connection())):
        release_module().upgrade()
    db.commit()
    db.expire_all()


def test_release_publishes_exact_study_and_opens_only_human_voting(db, make_user, clock, client):
    rows, unrelated = seed(db, make_user, clock)
    ids = [row.id for row in rows]
    evidence = {row.evaluation_id: row.cases for row in db.query(DatasetVersion)}
    before_dates = {row.id: (row.created_at, row.updated_at) for row in rows}
    upgrade(db)
    upgrade(db)
    for identifier in ids:
        evaluation = db.get(Evaluation, identifier)
        assert evaluation.participant_access == evaluation.result_visibility == "public"
        assert (evaluation.created_at, evaluation.updated_at) == before_dates[identifier]
        assert evaluation.model_ids == ["model/a", "model/b"]
        arena = db.get(ArenaChallenge, evaluation.arena_id)
        assert arena.access == (ArenaChallengeAccess.OPEN if evaluation.methods == ["human"] else ArenaChallengeAccess.EVALUATORS)
        assert arena.prompt == "Retain original instructions"
        response = client.get(f"/platform/evaluations/{identifier}")
        assert response.status_code == 200
        assert response.json()["can_view_results"]
    assert {row.evaluation_id: row.cases for row in db.query(DatasetVersion)} == evidence
    assert db.get(Evaluation, unrelated.id).result_visibility == "team"
    assert db.get(Evaluation, unrelated.id).participant_access == "team"
    public = client.get("/platform/evaluations").json()
    assert public["total"] == 7
    assert {item["id"] for item in public["items"]} == {str(identifier) for identifier in ids}


@pytest.mark.parametrize("change", ["wrong_owner", "unpublished", "different_method", "missing_evaluation"])
def test_release_refuses_changed_scope_without_partial_publication(db, make_user, clock, change):
    rows, _ = seed(db, make_user, clock)
    target = rows[0]
    if change == "wrong_owner":
        target.owner_id = make_user(name="different-owner").id
    elif change == "unpublished":
        target.status = "draft"
    elif change == "different_method":
        target.methods = ["script"]
    else:
        db.query(DatasetVersion).filter_by(evaluation_id=target.id).delete()
        db.delete(target)
    db.commit()
    with pytest.raises(RuntimeError, match="publication refused"):
        upgrade(db)
    db.rollback()
    assert all(row.result_visibility == row.participant_access == "team" for row in db.query(Evaluation))


def test_release_is_noop_on_an_installation_without_the_study(db):
    upgrade(db)
    assert db.query(Evaluation).count() == 0
