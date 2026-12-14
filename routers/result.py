from fastapi import APIRouter, status, HTTPException, Depends, Path, Body
from typing import Annotated, List, Optional
from sqlalchemy.orm import Session
from database import get_db
from schemas.result import ResultCreate, ResultRead, ResultReadNested, ResultReadWithChallenge
import uuid
from models.result import Result
from models.user import User
from auth import get_current_active_user, get_optional_user
from service import platform_access

router = APIRouter(prefix="/results", tags=["results"])

db_dependency = Annotated[Session, Depends(get_db)]


# ** result (submission_id) -> submission (model_id) -> model **
from models.challenge import Challenge
from models.submission import Submission
from models.model import Model


def _refuse_deleted_challenge(db: Session, challenge_id: uuid.UUID) -> None:
    """A deleted Challenge is gone from the arena: its results are 404 like
    the Challenge itself. Unknown ids keep their old answers."""
    deleted = (
        db.query(Challenge.deleted_at.isnot(None))
        .filter(Challenge.id == challenge_id)
        .scalar()
    )
    if deleted:
        raise HTTPException(status_code=404, detail="Challenge not found")


def _live_submission(db: Session, submission_id: uuid.UUID, user=None) -> Optional[Submission]:
    """The Submission, or None when it does not exist or was deleted: a
    deleted Submission's results are off the leaderboard."""
    submission = Submission.live(db).filter(Submission.id == submission_id).first()
    if submission is not None:
        evaluation = platform_access.for_benchmark(db, submission.challenge_id)
        if evaluation is not None and not platform_access.results_visible(db, evaluation, user):
            return None
    return submission


@router.get("/challenge/{challenge_id}", response_model=List[ResultReadNested], status_code=status.HTTP_200_OK)
async def get_results_by_challenge(
    db: db_dependency,
    user: Optional[User] = Depends(get_optional_user),
    challenge_id: uuid.UUID = Path(..., description="Challenge ID to get results for")
):
    """Get all results for a specific challenge"""
    _refuse_deleted_challenge(db, challenge_id)
    platform_access.guard_benchmark(db, challenge_id, user, results=True)
    # Get all submissions for the challenge
    submissions = Submission.live(db).filter(Submission.challenge_id == challenge_id).all()
    
    if not submissions:
        return []
    
    # Get submission IDs
    submission_ids = [submission.id for submission in submissions]
    
    # Get all results for these submissions
    results = db.query(Result).filter(Result.submission_id.in_(submission_ids)).all()
    
    nested_results = []
    for result in results:
        submission = _live_submission(db, result.submission_id, user)
        if not submission:
            continue
        model = db.query(Model).filter(Model.id == submission.model_id).first()
        if not model:
            continue
        
        model_data = {
            'id': model.id,
            'name': model.name,
            'created_at': model.created_at,
            'created_by': model.created_by,
            'updated_at': model.updated_at,
            'updated_by': model.updated_by
        }
        submission_data = {
            'id': submission.id,
            'user_id': submission.user_id,
            'model_id': submission.model_id,
            'challenge_id': submission.challenge_id,  # Include challenge_id
            'description': submission.description,
            'created_at': submission.created_at,
            'updated_at': submission.updated_at,
            'model': model_data
        }
        result_data = {
            'id': result.id,
            'type': result.type,
            'user_id': result.user_id,
            'submission_id': result.submission_id,
            'score': result.score,
            'created_by': result.created_by,
            'updated_by': result.updated_by,
            'created_at': result.created_at,
            'updated_at': result.updated_at,
            'submission': submission_data
        }
        nested_results.append(result_data)
    
    return nested_results

# ************ basic CRUD operations **************

@router.get("", response_model=List[ResultReadNested])
async def list_all_results(db: db_dependency, user: Optional[User] = Depends(get_optional_user)):
    """Get all results with nested submission and model data including challenge_id"""
    try:
        results = db.query(Result).all()
        
        nested_results = []
        for result in results:
            submission = _live_submission(db, result.submission_id, user)
            if not submission:
                continue
            model = db.query(Model).filter(Model.id == submission.model_id).first()
            if not model:
                continue
            
            model_data = {
                'id': model.id,
                'name': model.name,
                'created_at': model.created_at,
                'created_by': model.created_by,
                'updated_at': model.updated_at,
                'updated_by': model.updated_by
            }
            submission_data = {
                'id': submission.id,
                'user_id': submission.user_id,
                'model_id': submission.model_id,
                'challenge_id': submission.challenge_id,  # Include challenge_id
                'description': submission.description,
                'created_at': submission.created_at,
                'updated_at': submission.updated_at,
                'model': model_data
            }
            result_data = {
                'id': result.id,
                'type': result.type,
                'user_id': result.user_id,
                'submission_id': result.submission_id,
                'score': result.score,
                'created_by': result.created_by,
                'updated_by': result.updated_by,
                'created_at': result.created_at,
                'updated_at': result.updated_at,
                'submission': submission_data
            }
            nested_results.append(result_data)
            
        return nested_results
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/simple", response_model=List[ResultReadWithChallenge])
async def list_results_with_challenge_id(db: db_dependency, user: Optional[User] = Depends(get_optional_user)):
    """Get all results with challenge_id included directly (without nested data)"""
    try:
        results = db.query(Result).all()
        
        results_with_challenge = []
        for result in results:
            submission = _live_submission(db, result.submission_id, user)
            if not submission:
                continue
                
            result_data = {
                'id': result.id,
                'type': result.type,
                'user_id': result.user_id,
                'submission_id': result.submission_id,
                'challenge_id': submission.challenge_id,  # Add challenge_id from submission
                'score': result.score,
                'created_by': result.created_by,
                'updated_by': result.updated_by,
                'created_at': result.created_at,
                'updated_at': result.updated_at
            }
            results_with_challenge.append(result_data)
            
        return results_with_challenge
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/{result_id}", response_model=ResultRead)
async def get_result(db: db_dependency, result_id: uuid.UUID = Path(...), user: Optional[User] = Depends(get_optional_user)):
    result = db.query(Result).filter(Result.id == result_id).first()
    if not result or _live_submission(db, result.submission_id, user) is None:
        raise HTTPException(status_code=404, detail="Result not found")
    return result

@router.post("/create", response_model=ResultRead, status_code=status.HTTP_201_CREATED)
async def create_new_result(
    db: db_dependency,
    current_user: User = Depends(get_current_active_user),
    result: ResultCreate = Body(..., description="The result details for creating a new result.", example={
        "type": "WER",
        "submission_id": "123e4567-e89b-12d3-a456-426614174000",
        "score": 0.85
    })
):
    """Create a new result. The user is determined from the authenticated token."""
    try:
        submission = db.get(Submission, result.submission_id)
        if submission is not None and platform_access.for_benchmark(db, submission.challenge_id) is not None:
            raise HTTPException(403, "Evaluation results are produced by the scoring worker, not entered manually.")
        # Add user_id and audit fields from authenticated user
        result_data = result.model_dump()
        result_data['user_id'] = current_user.id
        result_data['created_by'] = current_user.username
        result_data['updated_by'] = current_user.username
        result_instance = Result(**result_data)
        db.add(result_instance)
        db.commit()
        db.refresh(result_instance)
        return result_instance
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))

@router.delete("/{result_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_result(
    db: db_dependency, 
    current_user: User = Depends(get_current_active_user),
    result_id: uuid.UUID = Path(..., description="ID of the result to delete")
):
    result = db.query(Result).filter(Result.id == result_id).first()
    if not result:
        raise HTTPException(status_code=404, detail="Result not found")
    
    # Only allow the owner to delete the result
    if result.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="You can only delete your own results")
    
    db.delete(result)
    db.commit()
    return {"message": "Result deleted successfully"}

# ********* basic CRUD operations ends here *************

@router.get("/debug/challenge/{challenge_id}")
async def debug_challenge_data(
    db: db_dependency,
    user: Optional[User] = Depends(get_optional_user),
    challenge_id: uuid.UUID = Path(..., description="Challenge ID to debug")
):
    """Debug endpoint to see all data for a challenge"""
    _refuse_deleted_challenge(db, challenge_id)
    platform_access.guard_benchmark(db, challenge_id, user, results=True)
    challenge = db.query(Challenge).filter(Challenge.id == challenge_id).first()
    
    # Get submissions
    submissions = Submission.live(db).filter(Submission.challenge_id == challenge_id).all()
    
    # Get all results
    all_results = [row for row in db.query(Result).all() if _live_submission(db, row.submission_id, user) is not None]
    
    # Get results for each submission
    submission_results = []
    for submission in submissions:
        results = db.query(Result).filter(Result.submission_id == submission.id).all()
        submission_results.append({
            "submission_id": str(submission.id),
            "submission_challenge_id": str(submission.challenge_id),
            "results_count": len(results),
            "results": [{"id": str(r.id), "score": r.score, "type": r.type} for r in results]
        })
    
    return {
        "challenge_exists": challenge is not None,
        "challenge_id": str(challenge_id),
        "submissions_count": len(submissions),
        "submissions": [{"id": str(s.id), "challenge_id": str(s.challenge_id)} for s in submissions],
        "total_results_in_db": len(all_results),
        "submission_results": submission_results
    }

@router.get("/debug/all-data")
async def debug_all_data(db: db_dependency, user: Optional[User] = Depends(get_optional_user)):
    """Debug endpoint to see all data in database"""
    from models.challenge import Challenge
    
    challenges = [row for row in db.query(Challenge).all() if (evaluation := platform_access.for_benchmark(db, row.id)) is None or platform_access.results_visible(db, evaluation, user)]
    submissions = [row for row in Submission.live(db).all() if _live_submission(db, row.id, user) is not None]
    results = [row for row in db.query(Result).all() if _live_submission(db, row.submission_id, user) is not None]
    
    return {
        "challenges": [{"id": str(c.id), "title": c.title} for c in challenges],
        "submissions": [{"id": str(s.id), "challenge_id": str(s.challenge_id), "user_id": s.user_id} for s in submissions],
        "results": [{"id": str(r.id), "submission_id": str(r.submission_id), "score": r.score} for r in results]
    }
