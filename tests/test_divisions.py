"""A login limited to some divisions (S, 2026-12-23): Sanket sees only Plastic, Paul only Sign."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import (
    Accommodation,
    Asset,
    AssetCategory,
    AssetMovement,
    Company,
    Employee,
    LeaveRequest,
    User,
    VisitVisa,
)

API = "/api/v1"
GONE = 404


@pytest.fixture
def two(db: Session) -> tuple[Employee, Employee]:
    """Everyone in Trading, but one person in Plastic with a company of their own; the manager sees Plastic only."""
    waiting = db.scalars(select(LeaveRequest).where(LeaveRequest.status == "pending")).first()
    assert waiting is not None
    mine = waiting.employee
    db.execute(update(Employee).values(division="TRADING"))
    db.execute(update(Employee).where(Employee.id == mine.id).values(division="PLASTIC"))
    other = db.scalar(
        select(Employee).where(
            Employee.division == "TRADING", Employee.status == "active", Employee.company_id != mine.company_id
        )
    )
    assert other is not None
    db.execute(update(User).where(User.username == "manager").values(divisions=["PLASTIC"]))
    db.expire_all()
    return mine, other


def test_lists_and_pages(client: TestClient, db: Session, two, as_manager, as_hr) -> None:
    mine, other = two
    me = client.get(f"{API}/auth/me", headers=as_manager).json()
    assert me["divisions"] == ["PLASTIC"] and [c["id"] for c in me["companies"]] == [mine.company_id]
    got = client.get(f"{API}/employees?size=500", headers=as_manager).json()
    assert [e["id"] for e in got["items"]] == [mine.id] and got["total"] == 1
    assert client.get(f"{API}/employees/{mine.id}", headers=as_manager).status_code == 200
    for path in ("", "/summary", "/balances", "/leaves", "/documents", "/tickets", "/files", "/stats", "/increments"):
        assert client.get(f"{API}/employees/{other.id}{path}", headers=as_manager).status_code == GONE, path
    assert client.get(f"{API}/employees/search", params={"q": other.emp_no}, headers=as_manager).json() == []
    # every list holds only that person's records; HR still gets the others
    for path in ("leaves", "documents", "tickets", "documents/renewals"):
        rows = client.get(f"{API}/{path}?size=500", headers=as_manager).json()["items"]
        ids = {x.get("employeeId") or (x.get("employee") or {}).get("id") for x in rows}
        assert ids <= {mine.id}, path
    assert client.get(f"{API}/leaves?size=1", headers=as_hr).json()["total"] > 1
    dash = client.get(f"{API}/dashboard", headers=as_manager).json()
    assert dash["figures"]["activeEmployees"] == 1 and len(dash["byCompany"]) == 1
    full = client.get(f"{API}/reports/full", headers=as_manager)
    if full.status_code == 200:
        assert [e["id"] for e in full.json()["employees"]] == [mine.id]


def test_leave_approvals(client: TestClient, db: Session, two, as_manager) -> None:
    mine, _ = two
    rows = client.get(f"{API}/approvals", headers=as_manager).json()
    assert rows and {db.get(LeaveRequest, r["leave"]["id"]).employee_id for r in rows} == {mine.id}
    hidden = db.scalar(select(LeaveRequest).where(LeaveRequest.employee_id != mine.id))
    assert hidden is not None
    assert client.get(f"{API}/leaves/{hidden.id}", headers=as_manager).status_code == GONE
    assert client.post(f"{API}/leaves/{hidden.id}/approve", json={}, headers=as_manager).status_code == GONE
    assert client.post(f"{API}/leaves/{hidden.id}/reject", json={"note": "x"}, headers=as_manager).status_code == GONE


def test_adding_and_moving_people(client: TestClient, db: Session, two, as_manager, as_admin) -> None:
    mine, _ = two
    roles = client.get(f"{API}/roles", headers=as_admin).json()
    role = next(r for r in roles if r["key"] == "manager")
    perms = sorted({*role["permissions"], "employees.edit", "employees.view"})
    client.patch(f"{API}/roles/{role['id']}", json={"permissions": perms}, headers=as_admin)
    r = client.patch(f"{API}/employees/{mine.id}", json={"division": "TRADING"}, headers=as_manager)
    assert r.status_code == 422 and "Plastic only" in r.text
    assert (
        client.patch(f"{API}/employees/{mine.id}", json={"designation": "CLERK"}, headers=as_manager).status_code == 200
    )


def test_assets_and_hand_overs(client: TestClient, db: Session, two, as_manager, as_admin) -> None:
    mine, other = two
    cat = db.scalar(select(AssetCategory).where(AssetCategory.code == "LAP"))
    assert cat is not None
    a, b, free = (
        Asset(category_id=cat.id, code=f"LAP-90{i}", name="X", status="assigned" if e else "free", employee_id=e)
        for i, e in enumerate((mine.id, other.id, None))
    )
    db.add_all([a, b, free])
    db.flush()
    asks = [
        AssetMovement(asset_id=x.id, category_id=cat.id, kind="returned", status="pending", from_employee_id=e)
        for x, e in ((a, mine.id), (b, other.id))
    ]
    for m in asks:
        m.on_date = mine.joining_date
    db.add_all(asks)
    db.flush()
    codes = {x["code"] for x in client.get(f"{API}/assets", headers=as_manager).json()}
    assert {"LAP-900", "LAP-902"} <= codes and "LAP-901" not in codes
    assert client.get(f"{API}/assets/{b.id}", headers=as_manager).status_code == GONE
    assert client.get(f"{API}/assets/{b.id}", headers=as_admin).status_code == 200
    waiting = client.get(f"{API}/asset-requests", headers=as_manager).json()
    seen = {x["id"] for x in waiting}
    assert {x["division"] for x in waiting} == {"PLASTIC"}  # shown on the Approvals page (S, 2026-12-24)
    assert asks[0].id in seen and asks[1].id not in seen
    url = f"{API}/asset-requests"
    assert client.post(f"{url}/{asks[1].id}/approve", json={"note": ""}, headers=as_manager).status_code == GONE
    assert client.post(f"{url}/{asks[0].id}/approve", json={"note": ""}, headers=as_manager).status_code == 200


def test_visit_visas_and_accommodation(client: TestClient, db: Session, two, as_manager, as_admin) -> None:
    mine, other = two
    names = [db.get(Company, e.company_id).name for e in two]
    db.add_all(VisitVisa(code=f"SPV90{i}", full_name=f"V{i}", company=n) for i, n in enumerate([*names, ""]))
    place = Accommodation(kind="company", name="Test house")
    db.add(place)
    db.flush()
    for e in (mine, other):
        e.accommodation_id = place.id
    db.flush()
    r = client.get(f"{API}/visit-visas", headers=as_manager)
    if r.status_code == 200:
        assert {v["code"] for v in r.json()} & {"SPV900", "SPV901", "SPV902"} == {"SPV900"}
    everyone = {v["code"] for v in client.get(f"{API}/visit-visas", headers=as_admin).json()}
    assert {"SPV900", "SPV901", "SPV902"} <= everyone
    out = client.get(f"{API}/accommodations/{place.id}", headers=as_manager).json()
    assert [o["id"] for o in out["occupants"]] == [mine.id] and out["hiddenOccupants"] == 1
    place.kind = "outside"  # a person's own flat: hidden when they are of another division
    db.flush()
    assert client.get(f"{API}/accommodations/{place.id}", headers=as_manager).status_code == 200
    mine.accommodation_id = None
    db.flush()
    assert client.get(f"{API}/accommodations/{place.id}", headers=as_manager).status_code == GONE
    assert place.id not in {a["id"] for a in client.get(f"{API}/accommodations", headers=as_manager).json()}
    mine.accommodation_id = place.id
    db.flush()
    out = client.get(f"{API}/accommodations/{place.id}", headers=as_admin).json()
    assert len(out["occupants"]) == 2 and out["hiddenOccupants"] == 0


def test_set_on_the_users_page(client: TestClient, db: Session, two, as_admin) -> None:
    options = client.get(f"{API}/users/division-options", headers=as_admin).json()
    assert [o["key"] for o in options] == ["PLASTIC", "TRADING"] and options[0]["people"] == 1
    users = {u["username"]: u for u in client.get(f"{API}/users", headers=as_admin).json()}
    assert users["manager"]["divisions"] == ["PLASTIC"] and users["hr1"]["divisions"] == []
    url = f"{API}/users/{users['manager']['id']}"
    r = client.patch(url, json={"divisions": ["trading", "PLASTIC"]}, headers=as_admin)
    assert r.status_code == 200 and r.json()["divisions"] == ["PLASTIC", "TRADING"]
    assert client.patch(url, json={"divisions": ["NOPE"]}, headers=as_admin).status_code == 422
    assert client.patch(url, json={"fullName": "Same"}, headers=as_admin).json()["divisions"] == ["PLASTIC", "TRADING"]
    assert client.patch(url, json={"divisions": []}, headers=as_admin).json()["divisions"] == []
    admin = f"{API}/users/{users['admin']['id']}"
    assert client.patch(admin, json={"divisions": ["PLASTIC"]}, headers=as_admin).status_code == 422


def test_heads_keep_people_the_login_does_not_see(
    client: TestClient, db: Session, two, as_manager, monkeypatch
) -> None:
    mine, other = two
    head = db.scalar(select(Employee).where(Employee.id.not_in([mine.id, other.id]), Employee.status == "active"))
    assert head is not None
    head.division = "PLASTIC"
    mine.heads, other.heads = [head], [head]
    db.flush()
    from app.services import heads

    login = db.scalar(select(User).where(User.username == "hr1"))
    assert login is not None
    login.employee_id = head.id
    monkeypatch.setattr(heads, "head_logins", lambda _db: [login])
    monkeypatch.setattr(heads, "is_head", lambda _db, _id: True)
    got = client.get(f"{API}/heads", headers=as_manager).json()
    assert [e["id"] for e in got[0]["team"]] == [mine.id]
    r = client.put(f"{API}/heads/{head.id}/team", json={"employeeIds": []}, headers=as_manager)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert mine.heads == [] and other.heads == [head]


def test_heads_page_shows_the_division_and_only_the_logins_own(
    client: TestClient, db: Session, two, as_manager, as_hr, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S, 2026-12-25: the division is on the page. The Plastic manager sees the Plastic head and Plastic staff only."""
    from app.services import heads

    mine, other = two
    plastic, trading = db.scalars(
        select(Employee).where(Employee.id.not_in([mine.id, other.id]), Employee.status == "active").limit(2)
    ).all()
    plastic.division = "PLASTIC"
    mine.heads, other.heads = [plastic, trading], [plastic, trading]
    db.flush()
    logins = [User(username=h.emp_no, full_name=h.full_name, employee_id=h.id) for h in (plastic, trading)]
    monkeypatch.setattr(heads, "head_logins", lambda _db: logins)
    got = client.get(f"{API}/heads", headers=as_manager).json()
    assert [(h["head"]["id"], h["head"]["division"]) for h in got] == [(plastic.id, "PLASTIC")]
    assert [(e["id"], e["division"]) for e in got[0]["team"]] == [(mine.id, "PLASTIC")]
    got = client.get(f"{API}/heads", headers=as_hr).json()
    assert [h["head"]["division"] for h in got] == ["PLASTIC", "TRADING"]
    assert all({e["division"] for e in h["team"]} == {"PLASTIC", "TRADING"} for h in got)
