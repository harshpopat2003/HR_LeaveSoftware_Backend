"""Activity log: everything is logged with who, what and when; only the System Administrator reads it."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog


def test_only_the_system_administrator_reads_the_log(
    client: TestClient, as_admin: dict[str, str], as_hr: dict[str, str], as_manager: dict[str, str]
) -> None:
    assert client.get("/api/v1/activity", headers=as_admin).status_code == 200
    assert client.get("/api/v1/activity/summary", headers=as_admin).status_code == 200
    for h in (as_hr, as_manager):
        assert client.get("/api/v1/activity", headers=h).status_code == 403
        assert client.get("/api/v1/activity/summary", headers=h).status_code == 403
    # the refused look is itself logged
    page = client.get("/api/v1/activity?action=denied", headers=as_admin).json()
    assert {x["actor"] for x in page["items"]} == {"hr1", "manager"}


def test_failed_sign_in_is_logged(client: TestClient, as_admin: dict[str, str]) -> None:
    client.post("/api/v1/auth/login", json={"username": "hr1", "password": "wrong-password"})
    client.post("/api/v1/auth/login", json={"username": "nobody-here", "password": "wrong-password"})
    page = client.get("/api/v1/activity?action=login_failed", headers=as_admin).json()
    assert {x["actor"] for x in page["items"]} == {"hr1", "nobody-here"}
    assert {x["area"] for x in page["items"]} == {"Sign-in"}


def test_export_is_logged(client: TestClient, as_admin: dict[str, str], as_manager: dict[str, str]) -> None:
    r = client.post(
        "/api/v1/activity/export", json={"file": "Employees-2026-12-09.xlsx", "rows": 207}, headers=as_manager
    )
    assert r.status_code == 204
    row = client.get("/api/v1/activity?area=Exports", headers=as_admin).json()["items"][0]
    assert row["actor"] == "manager" and row["label"] == "Employees-2026-12-09.xlsx" and row["after"]["rows"] == 207


def test_summary_groups_and_names(
    client: TestClient, db: Session, as_admin: dict[str, str], as_hr: dict[str, str], emp
) -> None:
    e = emp("SPE156")
    client.patch(f"/api/v1/employees/{e.id}", json={"designation": "Chief Accountant"}, headers=as_hr)
    s = client.get("/api/v1/activity/summary?user=hr1", headers=as_admin).json()
    assert s["total"] >= 1 and "hr1" in s["users"]
    assert {"key": "Employees", "count": 1} in s["byArea"]
    assert [x["key"] for x in s["byUser"]] == ["hr1"]
    page = client.get("/api/v1/activity?q=SPE156", headers=as_admin).json()
    assert page["total"] == 1


def test_a_change_with_no_log_of_its_own_still_gets_a_row(client: TestClient, db: Session) -> None:
    from app.services import audit

    assert audit.after_request(db, "POST", "/api/v1/something/new", 200, None, wrote=False) is True
    assert audit.after_request(db, "POST", "/api/v1/something/new", 200, None, wrote=True) is False
    assert audit.after_request(db, "GET", "/api/v1/employees", 200, None, wrote=False) is False
    db.flush()
    row = db.scalar(select(AuditLog).where(AuditLog.entity == "request").order_by(AuditLog.id.desc()))
    assert row is not None and row.label == "Add or change something" and row.area == "Other"
    assert row.after == {"address": "POST /api/v1/something/new"}
    audit.after_request(db, "DELETE", "/api/v1/roles/5", 403, None, wrote=False)
    db.flush()
    row = db.scalar(select(AuditLog).where(AuditLog.action == "denied").order_by(AuditLog.id.desc()))
    assert (
        row is not None and row.label == "Tried to delete a role without permission" and row.area == "Users and roles"
    )
