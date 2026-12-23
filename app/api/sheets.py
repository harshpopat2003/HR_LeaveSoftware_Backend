"""Fill-in sheets (S, 2026-12-16): download a sheet, fill it in Excel, upload it, check, apply.
See services/sheets.py for the rules."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import schemas as S
from app.db import get_db
from app.deps import Principal, require
from app.errors import not_found
from app.services import sheets

router = APIRouter(prefix="/sheets", tags=["sheets"])


@router.get("/employees", response_model=S.SheetOut)
def employee_sheet(
    only_missing: bool = False,
    company_id: int | None = None,
    country: str | None = Query(None, max_length=10),
    division: str | None = Query(None, max_length=40),
    company: str | None = Query(None, max_length=100),
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.SheetOut:
    return sheets.employee_sheet(db, p, only_missing, company_id, country, division, company)


@router.post("/employees/check", response_model=S.SheetCheckOut)
def check_employees(
    body: S.SheetIn, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.SheetCheckOut:
    return sheets.employees_check(db, p, body, apply=False)


@router.post("/employees/apply", response_model=S.SheetCheckOut)
def apply_employees(
    body: S.SheetIn, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.SheetCheckOut:
    return sheets.employees_check(db, p, body, apply=True)


def _asset_type(p: Principal, cat_id: int) -> None:
    """S, 2026-12-22: a role limited to some asset types fills in only those sheets."""
    if not p.sees_asset_type(cat_id):
        raise not_found("Asset category")


@router.get("/assets/{cat_id}", response_model=S.SheetOut)
def asset_sheet(
    cat_id: int, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.SheetOut:
    _asset_type(p, cat_id)
    return sheets.asset_sheet(db, p, cat_id)


@router.post("/assets/{cat_id}/check", response_model=S.SheetCheckOut)
def check_assets(
    cat_id: int, body: S.SheetIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.SheetCheckOut:
    _asset_type(p, cat_id)
    return sheets.assets_check(db, p, cat_id, body, apply=False)


@router.post("/assets/{cat_id}/apply", response_model=S.SheetCheckOut)
def apply_assets(
    cat_id: int, body: S.SheetIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.SheetCheckOut:
    _asset_type(p, cat_id)
    return sheets.assets_check(db, p, cat_id, body, apply=True)
