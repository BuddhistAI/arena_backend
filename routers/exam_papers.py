"""The questions of exam papers, for administrators. See ``service.exam_papers``."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.orm import Session

from auth import require_signed_in_admin
from database import get_db
from models import User
from ports.clock import Clock, get_clock
from schemas.platform import ExamPaperSave
from service import exam_papers as papers


def _private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/exam-papers", dependencies=[Depends(_private)])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(require_signed_in_admin)]
Now = Annotated[Clock, Depends(get_clock)]
PaperId = Annotated[str, Path(pattern=papers.PAPER_ID)]


@router.get("")
def list_papers(db: DB, _admin: Admin):
    return {"items": papers.summaries(db)}


@router.get("/questions")
def combined_questions(db: DB, _admin: Admin, ids: Annotated[str, Query(alias="papers", max_length=3000)]):
    """The questions of several papers, exactly as an evaluation would get them."""
    cases, used, repeated = papers.cases(db, papers.parse_ids(ids))
    return {"cases": cases, "papers": used, "repeated": repeated}


@router.get("/{paper_id}")
def read_paper(paper_id: PaperId, db: DB, _admin: Admin):
    return papers.read(db, paper_id)


@router.put("/{paper_id}")
def save_paper(paper_id: PaperId, body: ExamPaperSave, db: DB, admin: Admin, clock: Now):
    return papers.save(db, paper_id, body, admin, clock())
