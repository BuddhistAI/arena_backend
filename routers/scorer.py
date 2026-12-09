"""List Scorers: what the challenge form's Scorer dropdown and the public Docs page are filled from."""

from typing import List

from fastapi import APIRouter, status

from schemas.scorer import ScorerRead
from service import scorer_catalogue

router = APIRouter(prefix="/scorers", tags=["scorers"])


@router.get(
    "",
    response_model=List[ScorerRead],
    status_code=status.HTTP_200_OK,
)
def list_scorers():
    """Every Scorer with its name, label, Direction, parameter JSON schema (with defaults),
    Headline Metric display format, Public Summary declaration and the JSON schemas of one
    Input, Reference and Prediction value. Public: no sign-in needed."""
    return scorer_catalogue.list_scorers()
