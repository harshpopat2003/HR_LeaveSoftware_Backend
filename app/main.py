"""FastAPI application. Run with: uvicorn app.main:app --reload"""

from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from app import __version__, errors, mail_worker
from app.api import (
    accommodation,
    activity,
    admin,
    assets,
    auth,
    companies,
    dashboard,
    documents,
    employees,
    files,
    heads,
    increments,
    leave_salary,
    leaves,
    licenses,
    reports,
    self_service,
    sheets,
    system,
    tickets,
    visas,
)
from app.config import get_settings
from app.db import get_db
from app.deps import client_ip
from app.services import audit

API_PREFIX = "/api/v1"


def _after_request(request: Request, status: int, user_id: int | None, wrote: bool) -> None:
    """Activity log catch-all (see audit.after_request), on the same database session the endpoints use."""
    make = request.app.dependency_overrides.get(get_db, get_db)
    got = make()
    gen = got if isinstance(got, Generator) else None
    db = next(gen) if gen is not None else got
    try:
        if audit.after_request(db, request.method, request.url.path, status, user_id, wrote):
            db.commit()
    except Exception:  # noqa: BLE001 - logging must never break the answer already given
        db.rollback()
    finally:
        if gen is not None:
            gen.close()


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    stop = mail_worker.start()
    yield
    stop.set()


def create_app() -> FastAPI:
    s = get_settings()
    s.check_production()
    app = FastAPI(
        title="HR Leave API",
        version=__version__,
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        redoc_url=None,
        lifespan=_lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        # Behind Cloudflare the visitor's address is in CF-Connecting-IP; behind a host's proxy (Railway)
        # it is the first entry of X-Forwarded-For.
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        ip = request.headers.get("cf-connecting-ip") or forwarded or (request.client.host if request.client else "")
        token = client_ip.set(ip)
        log_rows: list[int] = []
        log_token = audit.written.set(log_rows)
        state = request.state  # shared with the endpoint, which puts the signed-in user here
        try:
            response = await call_next(request)
            if request.url.path.startswith(API_PREFIX):
                principal = getattr(state, "principal", None)
                await run_in_threadpool(
                    _after_request,
                    request,
                    response.status_code,
                    principal.id if principal else None,
                    bool(log_rows),
                )
        finally:
            audit.written.reset(log_token)
            client_ip.reset(token)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    errors.install(app)
    modules = (
        system,
        auth,
        companies,
        visas,
        employees,
        documents,
        leaves,
        leave_salary,
        tickets,
        dashboard,
        reports,
        admin,
        activity,
        assets,
        self_service,
        accommodation,
        files,
        heads,
        increments,
        licenses,
        sheets,
    )
    for module in modules:
        app.include_router(module.router, prefix=API_PREFIX)
    return app


app = create_app()
