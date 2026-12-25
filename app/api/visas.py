from fastapi import APIRouter, Depends, Query, Response
from pydantic.alias_generators import to_camel
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import today
from app.db import get_db
from app.deps import Principal, require
from app.errors import forbidden
from app.rules import form_rules
from app.services import employees as emp_svc
from app.services import present
from app.services import visas as svc
from app.services.rules import RulesCache

router = APIRouter(tags=["visas"])
MANAGE = "visas.manage"


# ---------------------------------------------------------------- visit visas
@router.get("/visit-visas", response_model=list[S.VisitVisaOut])
def list_visit_visas(
    stage: str | None = Query("open", pattern="^(open|e_visa|active|converted|cancelled|all)$"),
    q: str | None = Query(None, max_length=100),
    p: Principal = Depends(require(MANAGE)),
    db: Session = Depends(get_db),
) -> list[S.VisitVisaOut]:
    t = today()
    return [svc.visit_out(v, t) for v in svc.list_visits(db, p, None if stage == "all" else stage, q)]


@router.get("/visit-visas/next-code", response_model=S.NextCode)
def next_visit_code(p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)) -> S.NextCode:
    return S.NextCode(code=svc.next_visit_code(db))


@router.get("/visit-visas/options", response_model=S.VisitOptions)
def visit_options(p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)) -> S.VisitOptions:
    return svc.options(db, p)


@router.post("/visit-visas", response_model=S.VisitVisaOut, status_code=201)
def create_visit_visa(
    body: S.VisitVisaIn, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.VisitVisaOut:
    v = svc.create_visit(db, p, body)
    db.commit()
    return svc.visit_out(v, today())


@router.get("/visit-visas/{visit_id}", response_model=S.VisitVisaOut)
def get_visit_visa(
    visit_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.VisitVisaOut:
    return svc.visit_out(svc.get_visit(db, p, visit_id), today())


@router.put("/visit-visas/{visit_id}", response_model=S.VisitVisaOut)
def update_visit_visa(
    visit_id: int, body: S.VisitVisaIn, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.VisitVisaOut:
    v = svc.update_visit(db, p, svc.get_visit(db, p, visit_id), body)
    db.commit()
    return svc.visit_out(v, today())


@router.get("/visit-visas/{visit_id}/joining-form/fields", response_model=S.JoiningFormFields)
def joining_form_fields(
    visit_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.JoiningFormFields:
    category = svc.get_visit(db, p, visit_id).category
    return S.JoiningFormFields(
        required=[to_camel(field) for field, _ in form_rules.required(category)],
        workers_only=[] if category else [to_camel(field) for field, _ in form_rules.HOME_BANK],
    )


@router.put("/visit-visas/{visit_id}/joining-form", response_model=S.VisitVisaOut)
def save_joining_form(
    visit_id: int, body: S.JoiningForm, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.VisitVisaOut:
    v = svc.save_joining_form(db, p, svc.get_visit(db, p, visit_id), body)
    db.commit()
    return svc.visit_out(v, today())


@router.delete("/visit-visas/{visit_id}", status_code=204)
def delete_visit_visa(
    visit_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> Response:
    svc.delete_visit(db, p, svc.get_visit(db, p, visit_id))
    db.commit()
    return Response(status_code=204)


@router.post("/visit-visas/{visit_id}/e-visa", response_model=S.VisitVisaOut)
def move_to_evisa(
    visit_id: int, body: S.EVisaIn, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.VisitVisaOut:
    """S, 2026-12-23: the visa process starts and the person gets their real employee ID."""
    v = svc.move_to_evisa(db, p, svc.get_visit(db, p, visit_id), body)
    db.commit()
    return svc.visit_out(v, today())


@router.post("/visit-visas/{visit_id}/e-visa/undo", response_model=S.VisitVisaOut)
def back_to_visit_visa(
    visit_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.VisitVisaOut:
    v = svc.back_to_visit(db, p, svc.get_visit(db, p, visit_id))
    db.commit()
    return svc.visit_out(v, today())


@router.post("/visit-visas/{visit_id}/convert", response_model=S.EmployeeOut, status_code=201)
def convert_visit_visa(
    visit_id: int,
    body: S.EmployeeCreate,
    p: Principal = Depends(require(MANAGE)),
    db: Session = Depends(get_db),
) -> S.EmployeeOut:
    if not p.can("employees.edit"):
        raise forbidden("You need permission to add employees to do this.")
    e = svc.convert(db, p, svc.get_visit(db, p, visit_id), body)
    db.commit()
    db.refresh(e)
    return present.employee_out(e, today(), RulesCache(db), present.sees_private(p), present.sees_increments(p))


@router.post("/visit-visas/{visit_id}/cancel", response_model=S.CancelVisitOut, status_code=201)
def cancel_visit_visa(
    visit_id: int,
    body: S.CancelVisitVisaIn,
    p: Principal = Depends(require(MANAGE)),
    db: Session = Depends(get_db),
) -> S.CancelVisitOut:
    """Moves the visa to cancelled visas, or (S, 2026-12-16) makes it wait while the person's assets are handed
    back; it moves on its own when the last hand-back is approved."""
    c = svc.cancel_visit(db, p, svc.get_visit(db, p, visit_id), body)
    db.commit()
    return S.CancelVisitOut(cancelled=S.CancellationOut.model_validate(c) if c else None, waiting=c is None)


@router.post("/visit-visas/{visit_id}/cancel/stop", response_model=S.VisitVisaOut)
def stop_cancel_visit_visa(
    visit_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.VisitVisaOut:
    v = svc.stop_waiting_cancel(db, p, svc.get_visit(db, p, visit_id))
    db.commit()
    return svc.visit_out(v, today())


# ---------------------------------------------------------------- employees
@router.get("/employees/next-number", response_model=S.NextCode)
def next_employee_number(
    category: str = Query(pattern="^[ABC]$"),
    p: Principal = Depends(require("employees.view")),
    db: Session = Depends(get_db),
) -> S.NextCode:
    return S.NextCode(code=svc.next_employee_no(db, category))


@router.get("/employees/number-check", response_model=S.NumberCheck)
def check_employee_number(
    emp_no: str = Query("", max_length=20),
    category: str = Query(pattern="^[ABC]$"),
    country: S.Country = "UAE",
    employee_id: int | None = None,
    visit_id: int | None = None,
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.NumberCheck:
    return svc.number_check(db, p, emp_no.strip(), category, country, employee_id, visit_id)


@router.post("/employees/{employee_id}/cancel", response_model=S.CancellationOut, status_code=201)
def cancel_employee(
    employee_id: int,
    body: S.CancelEmployeeIn,
    p: Principal = Depends(require(MANAGE)),
    db: Session = Depends(get_db),
) -> S.CancellationOut:
    c = svc.cancel_employee(db, p, emp_svc.get(db, p, employee_id), body)
    db.commit()
    return S.CancellationOut.model_validate(c)


# ---------------------------------------------------------------- cancelled visas
@router.get("/cancellations", response_model=list[S.CancellationOut])
def list_cancellations(
    q: str | None = Query(None, max_length=100),
    source: str | None = Query(None, pattern="^(visit_visa|employee)$"),
    p: Principal = Depends(require(MANAGE)),
    db: Session = Depends(get_db),
) -> list[S.CancellationOut]:
    return [S.CancellationOut.model_validate(c) for c in svc.list_cancellations(db, p, q, source)]


@router.get("/cancellations/{cancel_id}", response_model=S.CancellationOut)
def get_cancellation(
    cancel_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.CancellationOut:
    return S.CancellationOut.model_validate(svc.get_cancellation(db, p, cancel_id))


@router.put("/cancellations/{cancel_id}", response_model=S.CancellationOut)
def update_cancellation(
    cancel_id: int,
    body: S.CancellationPatch,
    p: Principal = Depends(require(MANAGE)),
    db: Session = Depends(get_db),
) -> S.CancellationOut:
    c = svc.update_cancellation(db, p, svc.get_cancellation(db, p, cancel_id), body)
    db.commit()
    return S.CancellationOut.model_validate(c)


@router.delete("/cancellations/{cancel_id}", status_code=204)
def undo_cancellation(
    cancel_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> Response:
    svc.undo_cancellation(db, p, svc.get_cancellation(db, p, cancel_id))
    db.commit()
    return Response(status_code=204)
