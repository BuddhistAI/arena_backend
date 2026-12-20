"""What a person has done on the platform, for their own profile."""
from sqlalchemy import func

from models.battle import Battle, BattleStatus
from models.platform import CaseContribution, Evaluation


def summary(db, user_id):
    """Counts of ``user_id``'s own activity: votes cast, the challenges they
    voted in, questions of theirs accepted into others' evaluations, and the
    evaluations they set up (archived ones left out)."""
    # A Battle decided without its starter (``auto_result``) is not their Vote.
    voted = db.query(Battle).filter(Battle.user_id == user_id, Battle.status == BattleStatus.VOTED,
                                    Battle.auto_result.is_(None))
    votes = voted.count()
    challenges = voted.with_entities(func.count(func.distinct(Battle.arena_challenge_id))).scalar() or 0
    accepted = (db.query(CaseContribution.cases)
                .join(Evaluation, Evaluation.id == CaseContribution.evaluation_id)
                .filter(CaseContribution.user_id == user_id, CaseContribution.status == "accepted",
                        Evaluation.owner_id != user_id))
    questions = sum(len(cases or []) for (cases,) in accepted)
    evaluations = (db.query(func.count(Evaluation.id))
                   .filter(Evaluation.owner_id == user_id, Evaluation.status != "archived").scalar() or 0)
    return dict(votes=votes, challenges_voted_in=challenges, questions_accepted=questions,
                evaluations_created=evaluations)
