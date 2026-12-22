"""First sign-in: choose your own password, then the welcome tour; role before login details (S, 2026-12-21)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.email_templates import Email
from app.models import Role, User
from app.seed import seed_employee_login
from app.services import mailer

USERS = "/api/v1/users"
AUTH = "/api/v1/auth"


@pytest.fixture
def outbox():
    sent: list[tuple[str, Email]] = []
    mailer.set_sender(lambda to, mail: sent.append((to, mail)))
    yield sent
    mailer.set_sender(None)


def _role_id(db: Session, key: str) -> int:
    r = db.scalar(select(Role).where(Role.key == key))
    assert r is not None
    return r.id


def _sign_in(client: TestClient, username: str, password: str) -> tuple[dict[str, str], dict]:
    r = client.post(f"{AUTH}/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['accessToken']}"}, r.json()["user"]


def test_first_sign_in_must_change_password_then_tour(client: TestClient, db: Session, as_admin) -> None:
    body = {"loginType": "email", "fullName": "Owner Test", "email": "owner@example.com", "password": "Made-By-Admin-1",
            "roleId": _role_id(db, "manager")}  # fmt: skip
    r = client.post(USERS, json=body, headers=as_admin)
    assert r.status_code == 201, r.text
    assert r.json()["firstSignInDue"] is True and r.json()["credentialsWaiting"] is True

    h, me = _sign_in(client, "owner@example.com", "Made-By-Admin-1")
    assert me["firstSignIn"] is True and me["showTour"] is False
    blocked = client.get("/api/v1/employees", headers=h)
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "password_change_required"
    assert client.get(f"{AUTH}/me/tour", headers=h).status_code == 403
    assert client.get(f"{AUTH}/me", headers=h).status_code == 200

    change = {"currentPassword": "Made-By-Admin-1", "newPassword": "My-Own-Pass-9"}
    r = client.post(f"{AUTH}/change-password", json=change, headers=h)
    assert r.status_code == 204, r.text
    h, me = _sign_in(client, "owner@example.com", "My-Own-Pass-9")
    assert me["firstSignIn"] is False and me["showTour"] is True
    assert client.get("/api/v1/employees", headers=h).status_code == 200

    tour = client.get(f"{AUTH}/me/tour", headers=h).json()
    paths = [s["path"] for s in tour["steps"]]
    assert "Manager" in tour["intro"] and paths[0] == "/dashboard" and "/employees" in paths
    assert "/settings/users" not in paths and "/me/leave" not in paths and paths[-1] == "/settings/details"

    r = client.post(f"{AUTH}/me/tour/seen", headers=h)
    assert r.status_code == 200 and r.json()["showTour"] is False
    u = db.scalar(select(User).where(User.username == "owner@example.com"))
    assert u is not None and u.must_change_password is False and u.initial_password is None


def test_tour_is_different_for_each_role(client: TestClient, db: Session, headers_for, as_admin) -> None:
    admin = client.get(f"{AUTH}/me/tour", headers=as_admin).json()
    admin_paths = [s["path"] for s in admin["steps"]]
    assert "/settings/users" in admin_paths and "/approvals" in admin_paths and "/me" not in admin_paths

    steps = {s["path"]: s for s in admin["steps"]}
    assert steps["/employees"]["spots"][0]["target"] == "nav" and len(steps["/approvals"]["demos"]) == 2

    hr = {s["path"]: s for s in client.get(f"{AUTH}/me/tour", headers=headers_for("hr1")).json()["steps"]}
    demo = hr["/approvals"]["demos"][0]
    assert demo["formTitle"] == "What HR fills in" and any(f["required"] for f in demo["fields"])
    assert [x["state"] for x in demo["chain"] if x["you"]] == ["Your turn"]

    seed_employee_login(db, "SPW004")
    own = [s["path"] for s in client.get(f"{AUTH}/me/tour", headers=headers_for("spw004")).json()["steps"]]
    assert own[0] == "/me" and "/me/leave" in own and "/dashboard" not in own and "/employees" not in own


def test_role_must_be_assigned_before_login_details(client: TestClient, db: Session, as_admin, outbox) -> None:
    u = db.scalar(select(User).where(User.username == "hr1"))
    assert u is not None
    u.role_checked = False
    db.flush()
    listed = {x["username"]: x for x in client.get(USERS, headers=as_admin).json()}
    assert listed["hr1"]["roleChecked"] is False
    r = client.post(f"{USERS}/send-login-details", json={"userIds": [u.id]}, headers=as_admin)
    assert r.json()[0]["status"] == "skipped" and "role" in r.json()[0]["message"] and not outbox

    r = client.patch(f"{USERS}/{u.id}", json={"roleId": u.role_id}, headers=as_admin)
    assert r.status_code == 200 and r.json()["roleChecked"] is True
    r = client.post(f"{USERS}/send-login-details", json={"userIds": [u.id]}, headers=as_admin)
    assert r.json()[0]["status"] == "sent" and len(outbox) == 1


def test_password_rules_live_and_on_save(client: TestClient, db: Session, as_hr) -> None:
    r = client.post(f"{AUTH}/password-check", json={"password": ""}).json()
    assert r["ok"] is False and len(r["rules"]) == 7 and not any(x["met"] for x in r["rules"])
    bad = {
        x["key"]: x["met"] for x in client.post(f"{AUTH}/password-check", json={"password": "abc12345"}).json()["rules"]
    }
    assert bad["length"] and not bad["upper"] and not bad["symbol"] and not bad["series"]
    assert client.post(f"{AUTH}/password-check", json={"password": "Tiger#Moon72"}).json()["ok"] is True
    for weak in ("Tiger#Moon123", "Tiiiger#72x", "tiger#moon72"):
        assert client.post(f"{AUTH}/password-check", json={"password": weak}).json()["ok"] is False, weak
    # S, 2026-12-22: names and common words are allowed now
    for fine in ("Password#72", "Hr1#Tiger72x"):
        r2 = client.post(f"{AUTH}/password-check", json={"password": fine}, headers=as_hr).json()
        assert r2["ok"] is True and {x["key"] for x in r2["rules"]}.isdisjoint({"personal", "common"}), fine
    r = client.post(f"{AUTH}/change-password", json={"currentPassword": "demo123", "newPassword": "abcdefgh1"},
                    headers=as_hr)  # fmt: skip
    assert r.status_code == 422 and "capital letter" in r.json()["error"]["message"]
