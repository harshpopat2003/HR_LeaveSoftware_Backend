"""Salary increments on the employee page (S, 2026-12-14): HR, Manager or Finance (increments.manage)."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app import schemas as S
from app.db import get_db
from app.deps import Principal, ensure_company, require
from app.rules import file_rules as F
from app.services import employees
from app.services import increments as svc

router = APIRouter(tags=["increments"])
PERM = "increments.manage"


@router.get("/employees/{employee_id}/increments", response_model=S.IncrementList)
def list_increments(
    employee_id: int, p: Principal = Depends(require(PERM)), db: Session = Depends(get_db)
) -> S.IncrementList:
    e = employees.get(db, p, employee_id)
    return S.IncrementList(increments=svc.list_for(db, e), can_manage=True, max_files=F.INCREMENT_MAX_FILES)


@router.post("/employees/{employee_id}/increments", response_model=S.IncrementStartOut, status_code=201)
def start_increment(
    employee_id: int, body: S.IncrementIn, p: Principal = Depends(require(PERM)), db: Session = Depends(get_db)
) -> S.IncrementStartOut:
    """Step 1: the date and note, and a 5-minute upload link for each document."""
    out = svc.start(db, p, employees.get(db, p, employee_id), body)
    db.commit()
    return out


@router.post("/increments/{inc_id}/finish", response_model=S.IncrementList)
def finish_increment(
    inc_id: int, p: Principal = Depends(require(PERM)), db: Session = Depends(get_db)
) -> S.IncrementList:
    """Step 2: once the documents are uploaded. A bad upload removes the whole increment."""
    inc, e = svc.get(db, inc_id)
    ensure_company(p, e.company_id, "Employee")
    try:
        svc.finish(db, p, inc, e)
    except Exception:
        db.commit()
        raise
    db.commit()
    return S.IncrementList(increments=svc.list_for(db, e), can_manage=True, max_files=F.INCREMENT_MAX_FILES)


@router.delete("/increments/{inc_id}", status_code=204)
def remove_increment(inc_id: int, p: Principal = Depends(require(PERM)), db: Session = Depends(get_db)) -> Response:
    inc, e = svc.get(db, inc_id)
    ensure_company(p, e.company_id, "Employee")
    svc.remove(db, p, inc, e)
    db.commit()
    return Response(status_code=204)
