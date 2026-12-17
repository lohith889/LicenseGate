"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.admin import router as admin_router
from app.api.licenses import router as licenses_router
from app.compiler.policy_store import refresh
from app.config import Settings
from app.db.session import init_db, make_engine, make_sessionmaker
from app.errors import LGError
from app.proxy.router import router as proxy_router
from app.security.redaction import REDACTOR, install_log_redaction
from app.security.vault import Vault
from app.state import ClientFactory, LGState, default_client_factory


def create_app(settings: Settings | None = None,
               client_factory: ClientFactory | None = None,
               llm_factory: Callable[[], Any] | None = None) -> FastAPI:
    settings = settings or Settings()  # type: ignore[call-arg]  # values come from env
    install_log_redaction()
    for secret in (settings.master_key, settings.key_hmac_secret, settings.admin_token):
        REDACTOR.register(secret.get_secret_value())

    engine = make_engine(settings.database_url)
    init_db(engine)
    state = LGState(settings=settings, sessions=make_sessionmaker(engine),
                    vault=Vault(settings.master_key.get_secret_value()),
                    client_factory=client_factory or default_client_factory,
                    llm_factory=llm_factory)
    with state.sessions() as boot:
        refresh(boot, state.policies)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await state.aclose()
        engine.dispose()

    app = FastAPI(title="LicenseGate", version="0.1.0", lifespan=lifespan)
    app.state.lg = state

    @app.exception_handler(LGError)
    async def _lg_error(_: Request, exc: LGError) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": exc.code, "message": ""}
        return JSONResponse(status_code=exc.status_code, content={"error": detail})

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Strip submitted input from the error so a key in a bad request is never echoed back.
        errors = [{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse(status_code=422,
                            content={"error": {"code": "LG_INPUT_INVALID", "details": errors}})

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(admin_router)
    app.include_router(licenses_router)
    app.include_router(proxy_router)
    return app
