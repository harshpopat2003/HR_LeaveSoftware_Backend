"""A visit visa person as head of department (S, 2026-12-25)."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EmailQueue, Employee, LeaveApproval, User, VisitVisa
from app.services import heads
from tests.conftest import LEAVE_FORM, answered
from tests.test_approve_in_place import hr_manager  # noqa: F401
from tests.test_heads import API, _away, _free_employees, _hods, _in, _leave, _make_head
from tests.test_visit_visa_people import _role, _visit

Headers = dict[str, str]
PASSWORD = "Made-By-Admin-1"


@pytest.fixture
def visa_head(client: TestClient, db: Session, as_admin: Headers, as_hr: Headers, headers_for):  # type: ignore[no-untyped-def]
    """A head of department on a visit visa, made on the Users page: (visit visa, the headers of their login)."""
    v = _visit(client, as_hr, "Visa Head")
    body = {"loginType": "employee", "visitVisaId": v["id"], "fullName": "Visa Head", "password": PASSWORD,
            "email": "visa.head@example.com", "roleId": _role(db, "head_of_department")}  # fmt: skip
    r = client.post(f"{API}/users", json=body, headers=as_admin)
    assert r.status_code == 201, r.text
    assert r.json()["username"] == v["code"]
    u = db.scalars(select(User).where(User.visit_visa_id == v["id"])).one()
    u.must_change_password = False
    db.flush()
    return v, headers_for(u.username)


def _set_team(client: TestClient, h: Headers, v: dict[str, Any], *team: Employee) -> dict[str, Any]:
    r = client.put(
        f"{API}/heads/{v['id']}/team", params={"kind": "visit_visa"}, json={"employeeIds": [e.id for e in team]},
        headers=h,
    )  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


def test_they_see_only_their_team(client: TestClient, db: Session, as_hr: Headers, visa_head) -> None:  # type: ignore[no-untyped-def]
    v, h = visa_head
    a, other = _free_employees(db, 2)
    row = next(x for x in client.get(f"{API}/heads", headers=as_hr).json() if x["username"] == v["code"])
    assert row["head"]["kind"] == "visit_visa" and row["head"]["division"] == "PLASTIC" and row["team"] == []
    assert [x["empNo"] for x in _set_team(client, as_hr, v, a)["team"]] == [a.emp_no]

    me = client.get(f"{API}/auth/me", headers=h).json()
    assert me["teamOnly"] is True and me["employeeId"] is None and me["subtitle"] == f"{v['code']} · Visit visa"
    team = client.get(f"{API}/self/team", headers=h).json()
    assert [m["person"]["empNo"] for m in team["members"]] == [a.emp_no]
    assert team["ownLeave"] == "To apply for your own leave, contact HR."
    tour = client.get(f"{API}/auth/tour", headers=h).json()
    assert "/me/leave" not in str(tour)
    # nothing of the company, and no pages of their own
    for path in ("employees", "visit-visas", "leaves", "assets", "heads", "files/folders", "leave-salary", "users"):
        assert client.get(f"{API}/{path}", headers=h).status_code == 403, path
    for path in ("self/overview", "self/details", "self/assets"):
        assert client.get(f"{API}/{path}", headers=h).status_code == 404, path
    assert client.get(f"{API}/self/team/{other.id}/form", headers=h).status_code == 404


def test_approve_record_and_email(client: TestClient, db: Session, as_hr: Headers, visa_head, headers_for) -> None:  # type: ignore[no-untyped-def]
    v, h = visa_head
    a, b = _free_employees(db, 2)
    # an employee with the same id as the visit visa is somebody else
    hb = headers_for(_make_head(db, b))
    a.heads = [b]
    db.flush()
    _set_team(client, as_hr, v, a)
    lv = _leave(client, as_hr, a, _in(30), _in(31))
    assert _hods(lv) == {"Visa Head": "waiting", b.full_name: "waiting"}
    sent = db.scalars(select(EmailQueue).where(EmailQueue.leave_id == lv["id"], EmailQueue.to_address != "")).all()
    assert ("hod", "visa.head@example.com") in [(m.step, m.to_address) for m in sent]
    mail = next(m for m in sent if m.to_address == "visa.head@example.com")
    assert "/me/team" in mail.text
    assert [x["id"] for x in client.get(f"{API}/self/team", headers=h).json()["waiting"]] == [lv["id"]]
    url = f"{API}/self/team/leaves/{lv['id']}"
    r = client.post(f"{url}/approve", json={"note": ""}, headers=h)
    assert r.status_code == 200 and _hods(r.json()) == {"Visa Head": "approved", b.full_name: "waiting"}
    assert client.post(f"{url}/approve", json={"note": ""}, headers=h).status_code == 409  # once
    assert client.post(f"{url}/approve", json={"note": ""}, headers=hb).status_code == 200
    lv = client.get(f"{API}/leaves/{lv['id']}", headers=as_hr).json()
    assert lv["mySteps"] == ["hr"]

    # recorded by them: approved at once, the other head still approves
    answered(db, lv["id"])
    body = {
        "employeeId": a.id,
        **LEAVE_FORM,
        "leaveType": "annual",
        "startDate": _in(60),
        "endDate": _in(61),
        "reason": "",
    }
    assert client.post(f"{API}/self/team/leaves/preview", json=body, headers=h).json()["ok"]
    r = client.post(f"{API}/self/team/leaves", json=body, headers=h)
    assert r.status_code == 201, r.text
    assert _hods(r.json()["leave"]) == {"Visa Head": "approved", b.full_name: "waiting"}
    # and one rejection ends it
    answered(db, r.json()["leave"]["id"])
    lv = _leave(client, as_hr, a, _in(90), _in(91))
    url = f"{API}/self/team/leaves/{lv['id']}"
    assert client.post(f"{url}/reject", json={"note": "Busy month"}, headers=h).json()["status"] == "rejected"


def test_in_their_place_and_ids_do_not_mix(  # type: ignore[no-untyped-def]
    client: TestClient,
    db: Session,
    as_hr: Headers,
    visa_head,
    hr_manager,  # noqa: F811
) -> None:
    v, _ = visa_head
    (a,) = _free_employees(db, 1)
    _set_team(client, as_hr, v, a)
    twin = db.get(Employee, v["id"])  # an employee with the same id, away today: the visit visa head is still asked
    if twin is not None and twin.id != a.id:
        _away(db, twin, 0, 5)
    lv = _leave(client, as_hr, a, _in(30), _in(31))
    assert _hods(lv) == {"Visa Head": "waiting"}
    url = f"{API}/leaves/{lv['id']}"
    step = next(s for s in client.get(url, headers=hr_manager).json()["approvals"] if s["step"] == "hod")
    assert step["inPlace"] and step["headKind"] == "visit_visa" and step["headId"] == v["id"]
    wrong = {"step": "hod", "headId": v["id"], "headKind": "employee"}
    assert client.post(f"{url}/approve", json=wrong, headers=hr_manager).status_code == 422
    r = client.post(f"{url}/approve", json=wrong | {"headKind": "visit_visa"}, headers=hr_manager)
    assert r.status_code == 200, r.text
    step = next(s for s in r.json()["approvals"] if s["step"] == "hod")
    assert step["status"] == "approved" and step["note"] == "In place of Visa Head."


def test_made_an_employee_keeps_the_team(  # type: ignore[no-untyped-def]
    client: TestClient, db: Session, as_hr: Headers, as_admin: Headers, visa_head, headers_for
) -> None:
    v, h = visa_head
    a, b, new = _free_employees(db, 3)
    _set_team(client, as_hr, v, a, b)
    done = _leave(client, as_hr, a, _in(30), _in(31))
    open_ = _leave(client, as_hr, b, _in(30), _in(31))
    client.post(f"{API}/self/team/leaves/{done['id']}/approve", json={"note": ""}, headers=h)
    # what Make employee does (its own checks are in test_evisa.py)
    visit = db.get(VisitVisa, v["id"])
    assert visit is not None
    visit.stage, visit.employee_id = "converted", new.id
    heads.made_employee(db, visit, new)
    db.expire_all()
    assert a.heads == b.heads == [new] and a.visit_heads == []
    row = db.scalars(select(LeaveApproval).where(LeaveApproval.leave_id == done["id"])).one()
    assert (row.head_id, row.head_visit_visa_id) == (new.id, None)
    # until the login is replaced, the old one still works, so no leave goes past them
    assert _hods(client.get(f"{API}/leaves/{open_['id']}", headers=as_hr).json()) == {new.full_name: "waiting"}
    assert len(client.get(f"{API}/self/team", headers=h).json()["members"]) == 2
    old = db.scalars(select(User).where(User.visit_visa_id == v["id"])).one()
    hn = headers_for(_make_head(db, new))
    rows = [x for x in client.get(f"{API}/heads", headers=as_hr).json() if x["head"]["id"] == new.id]
    assert [x["username"] for x in rows] == [new.emp_no.lower()] or [x["username"] for x in rows] == [new.emp_no]
    assert client.delete(f"{API}/users/{old.id}", headers=as_admin).status_code == 200
    url = f"{API}/self/team/leaves/{open_['id']}/approve"
    assert client.post(url, json={"note": ""}, headers=hn).status_code == 200


def test_convert_moves_the_team(client: TestClient, db: Session, as_hr: Headers, visa_head, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The Make employee button itself."""
    from app.services import files

    v, _ = visa_head
    (a,) = _free_employees(db, 1)
    _set_team(client, as_hr, v, a)
    visit = db.get(VisitVisa, v["id"])
    assert visit is not None
    visit.stage, visit.emp_no, visit.category = "e_visa", "SPE950", "A"
    db.flush()
    monkeypatch.setattr(files, "evisa_papers", lambda db, v: ([], []))
    body = {"empNo": "SPE950", "firstName": "Visa", "lastName": "Head", "category": "A", "division": "PLASTIC",
            "companyId": a.company_id, "departmentId": a.department_id, "joiningDate": "2026-11-12"}  # fmt: skip
    r = client.post(f"{API}/visit-visas/{v['id']}/convert", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    db.expire_all()
    assert [x.emp_no for x in a.heads] == ["SPE950"] and a.visit_heads == []


def test_cancelled_visa_is_no_head(client: TestClient, db: Session, as_hr: Headers, visa_head) -> None:  # type: ignore[no-untyped-def]
    v, h = visa_head
    (a,) = _free_employees(db, 1)
    _set_team(client, as_hr, v, a)
    lv = _leave(client, as_hr, a, _in(30), _in(31))
    r = client.post(f"{API}/visit-visas/{v['id']}/cancel", json={"lastWorkingDay": None}, headers=as_hr)
    assert r.status_code in (200, 201), r.text
    db.expire_all()
    assert a.visit_heads == [] and client.get(f"{API}/self/team", headers=h).status_code == 404
    lv = client.get(f"{API}/leaves/{lv['id']}", headers=as_hr).json()
    assert _hods(lv) == {} and lv["mySteps"] == ["hr"]  # HR and Finance go ahead
    assert v["code"] not in [x["username"] for x in client.get(f"{API}/heads", headers=as_hr).json()]


def test_not_in_no_head_list_and_roles(client: TestClient, db: Session, as_hr: Headers, as_admin, visa_head) -> None:  # type: ignore[no-untyped-def]
    v, _ = visa_head
    (a,) = _free_employees(db, 1)

    def missing() -> set[str]:
        out = client.get(f"{API}/heads/missing", headers=as_hr).json()
        return {p["empNo"] for d in out["divisions"] for p in d["people"]}

    assert a.emp_no in missing()
    _set_team(client, as_hr, v, a)
    assert a.emp_no not in missing()
    # the roles that need an employee record are still refused; an office role and back are fine
    u = db.scalars(select(User).where(User.visit_visa_id == v["id"])).one()
    for role, code in (("employee", 422), ("it_asset_handler", 422), ("hr", 200), ("head_of_department", 200)):
        r = client.patch(f"{API}/users/{u.id}", json={"roleId": _role(db, role)}, headers=as_admin)
        assert r.status_code == code, (role, r.text)
