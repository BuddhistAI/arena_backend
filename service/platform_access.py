"""One access rule for the platform and the existing direct API routes.

Participation and result visibility are independent. Legacy evaluations with
no platform record keep their previous public behavior. A draft is owner-only.
"""
from fastapi import HTTPException
from sqlalchemy.orm import Session
from models.platform import Evaluation, EvaluationMember
from models.user import ADMIN_ROLE, User


def manages(evaluation: Evaluation, user: User | None) -> bool:
    return user is not None and (user.role == ADMIN_ROLE or evaluation.owner_id == user.id)


def member(db: Session, evaluation: Evaluation, user: User | None) -> bool:
    if manages(evaluation, user):
        return True
    if user is None or getattr(evaluation, "_legacy_id", None):
        return False
    return db.get(EvaluationMember, (evaluation.id, user.id)) is not None


def visible(db: Session, evaluation: Evaluation, user: User | None) -> bool:
    if manages(evaluation, user):
        return True
    if evaluation.status == "draft":
        return False
    return evaluation.participant_access == "public" or evaluation.result_visibility == "public" or member(db, evaluation, user)


def results_visible(db: Session, evaluation: Evaluation, user: User | None) -> bool:
    if manages(evaluation, user):
        return True
    if evaluation.status == "draft":
        return False
    return evaluation.result_visibility == "public" or member(db, evaluation, user)


def participates(db: Session, evaluation: Evaluation, user: User | None) -> bool:
    if evaluation.status != "published":
        return False
    return evaluation.participant_access == "public" or member(db, evaluation, user)


def materials_visible(db: Session, evaluation: Evaluation, user: User | None) -> bool:
    """Public scores do not make a team's source text or skill files public."""
    if manages(evaluation, user):
        return True
    if evaluation.status == "draft":
        return False
    return evaluation.participant_access == "public" or member(db, evaluation, user)


def grading_is_blind(evaluation: Evaluation, user: User | None) -> bool:
    """People and an AI judge grade the same saved answers in this open test:
    whoever does not manage it must not see which AI gave an answer, or what
    the judge chose, before the test is closed."""
    return bool(evaluation.shared_answers) and evaluation.status != "archived" and not manages(evaluation, user)


def for_arena(db: Session, arena_id):
    return db.query(Evaluation).filter(Evaluation.arena_id == arena_id).first()


def for_benchmark(db: Session, benchmark_id):
    return db.query(Evaluation).filter(Evaluation.benchmark_id == benchmark_id).first()


def guard(db: Session, evaluation: Evaluation | None, user: User | None, *, results=False, participation=False, materials=False):
    if evaluation is None:
        return
    allowed = materials_visible(db, evaluation, user) if materials else participates(db, evaluation, user) if participation else (
        results_visible(db, evaluation, user) if results else visible(db, evaluation, user)
    )
    if not allowed:
        # Do not reveal the existence of a team's evaluation to an outsider.
        raise HTTPException(404, "Evaluation not found or not shared with you.")


def guard_arena(db, arena_id, user, **options):
    guard(db, for_arena(db, arena_id), user, **options)


def guard_benchmark(db, benchmark_id, user, **options):
    guard(db, for_benchmark(db, benchmark_id), user, **options)


def guard_submission(db, submission, user, *, materials=False):
    if submission is None:
        return
    evaluation = for_benchmark(db, submission.challenge_id)
    # A participant can always inspect their own submission's result.
    if evaluation is not None and user is not None and submission.user_id == user.id:
        return
    guard(db, evaluation, user, results=True)
    if materials:
        guard(db, evaluation, user, materials=True)
