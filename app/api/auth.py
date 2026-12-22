from fastapi import APIRouter, Cookie, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app import schemas as S
from app.config import get_settings
from app.db import get_db
from app.deps import Principal, current_principal
from app.errors import AppError
from app.models import User
from app.security import decode_access_token
from app.services import accounts, auth, avatars, password_rules, tour

router = APIRouter(prefix="/auth", tags=["auth"])

COOKIE = "hr_refresh"
_bearer = HTTPBearer(auto_error=False)
COOKIE_PATH = "/api/v1/auth"


def _set_cookie(resp: Response, token: str) -> None:
    s = get_settings()
    resp.set_cookie(
        COOKIE,
        token,
        max_age=s.refresh_token_days * 86400,
        httponly=True,
        secure=s.cookie_secure,
        samesite="strict",
        path=COOKIE_PATH,
    )


@router.post("/login", response_model=S.TokenOut)
def login(body: S.LoginIn, request: Request, response: Response, db: Session = Depends(get_db)) -> S.TokenOut:
    out, token = auth.login(db, body.username, body.password, request.headers.get("user-agent", ""))
    _set_cookie(response, token)
    return out


@router.post("/refresh", response_model=S.TokenOut)
def refresh(
    request: Request, response: Response, db: Session = Depends(get_db), hr_refresh: str | None = Cookie(None)
) -> S.TokenOut:
    out, token = auth.refresh(db, hr_refresh, request.headers.get("user-agent", ""))
    _set_cookie(response, token)
    return out


@router.post("/logout", status_code=204)
def logout(response: Response, db: Session = Depends(get_db), hr_refresh: str | None = Cookie(None)) -> Response:
    auth.logout(db, hr_refresh)
    response.status_code = 204
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    return response


@router.put("/me/preferences", response_model=S.MeOut)
def save_preferences(
    body: S.Preferences, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.MeOut:
    """The signed-in user's own settings: look (light/dark) and the company and division to open with."""
    return auth.save_preferences(db, p.user, body)


@router.put("/me/menu", response_model=S.MeOut)
def save_menu(body: S.MenuState, p: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> S.MeOut:
    """The signed-in user's pinned pages and folded headings in the sidebar."""
    return auth.save_menu(db, p.user, body)


@router.post("/me/avatar", response_model=S.AvatarStartOut)
def start_avatar(
    body: S.AvatarStartIn, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.AvatarStartOut:
    """Profile picture, step 1: a 5-minute link to upload it to."""
    key, t = avatars.start(db, p.user, body.content_type, body.size)
    return S.AvatarStartOut(key=key, upload=S.UploadTargetOut(url=t.url, method=t.method, headers=t.headers))


@router.post("/me/avatar/finish", response_model=S.MeOut)
def finish_avatar(
    body: S.AvatarFinishIn, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.MeOut:
    avatars.finish(db, p.user, body.key)
    db.commit()
    return auth.me(db, p.user)


@router.delete("/me/avatar", response_model=S.MeOut)
def remove_avatar(p: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> S.MeOut:
    avatars.remove(db, p.user)
    db.commit()
    return auth.me(db, p.user)


@router.post("/password-check", response_model=S.PasswordCheckOut)
def password_check(
    body: S.PasswordCheckIn,
    db: Session = Depends(get_db),
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> S.PasswordCheckOut:
    """Which password rules the typed password meets, for the live checklist (S, 2026-12-22). Nothing is saved."""
    who = _who(db, body.token, creds)
    rules = password_rules.check(body.password, who.username if who else "", who.full_name if who else "")
    return S.PasswordCheckOut(
        ok=all(r.met for r in rules), rules=[S.PasswordRuleOut(key=r.key, label=r.label, met=r.met) for r in rules]
    )


def _who(db: Session, token: str, creds: HTTPAuthorizationCredentials | None) -> User | None:
    """The login the password is for: from a reset link token, or the signed-in person. None if neither."""
    if token:
        try:
            return accounts.reset_user(db, token)
        except AppError:
            return None
    if creds is not None and creds.scheme.lower() == "bearer":
        uid = decode_access_token(creds.credentials)
        return db.get(User, uid) if uid is not None else None
    return None


@router.get("/reset-password/{token}", response_model=S.ResetLinkCheckOut)
def check_reset_link(token: str, db: Session = Depends(get_db)) -> S.ResetLinkCheckOut:
    username, minutes = accounts.check_reset(db, token)
    return S.ResetLinkCheckOut(username=username, minutes_left=minutes)


@router.post("/reset-password", status_code=204)
def reset_password(body: S.ResetLinkIn, db: Session = Depends(get_db)) -> Response:
    accounts.reset_with_link(db, body.token, body.new_password)
    return Response(status_code=204)


@router.post("/change-password", status_code=204)
def change_password(
    body: S.ChangePasswordIn, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> Response:
    auth.change_password(db, p.user, body.current_password, body.new_password)
    resp = Response(status_code=204)
    resp.delete_cookie(COOKIE, path=COOKIE_PATH)
    return resp


@router.get("/me/tour", response_model=S.TourOut)
def get_tour(p: Principal = Depends(current_principal)) -> S.TourOut:
    """The welcome tour for this login: one stop for each page its role can open (S, 2026-12-21)."""
    return tour.steps_for(p)


@router.post("/me/tour/seen", response_model=S.MeOut)
def tour_seen(p: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> S.MeOut:
    """The person finished or skipped the welcome tour: it does not start again by itself."""
    tour.mark_seen(db, p.user)
    return auth.me(db, p.user)


@router.get("/me", response_model=S.MeOut)
def me(p: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> S.MeOut:
    return auth.me(db, p.user)
