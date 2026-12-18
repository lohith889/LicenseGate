import secrets
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, SecretStr
from sqlalchemy import select

from app.api.admin import _key_out, audit_verify, revoke_key, vendor_forecast
from app.audit.chain import append_audit
from app.db.models import UsageEvent, Vendor, VirtualKey

COOKIE = "__Host-lg-console"
TTL = 1800
RANK = {"viewer": 1, "reviewer": 2, "admin": 3}
FEED_FIELDS = ("id", "ts", "request_id", "team", "service", "env", "method", "endpoint",
               "status_code", "latency_ms", "outcome")


class Login(BaseModel):
    token: SecretStr


def secure(request: Request, response: Response) -> None:
    if request.url.scheme != "https" or request.headers.get("x-lg-console") != "1":
        raise HTTPException(403)
    response.headers["Cache-Control"] = "no-store"


def session_id(request: Request) -> str:
    return sha256(request.cookies.get(COOKIE, "").encode()).hexdigest()


def record(request: Request, role: str, action: str) -> None:
    with request.app.state.lg.sessions() as db:
        append_audit(db, actor=role, action=action, target="console")
        db.commit()


def install_console(app: FastAPI) -> None:
    sessions: dict[str, tuple[str, float]] = {}
    router = APIRouter(prefix="/api/console", dependencies=[Depends(secure)])

    async def identify(request: Request) -> str:
        role, expiry = sessions.get(session_id(request), ("", 0))
        if expiry <= time.monotonic():
            sessions.pop(session_id(request), None)
            raise HTTPException(401)
        return role

    @router.post("/login")
    async def login(body: Login, request: Request, response: Response) -> dict[str, str]:
        settings = app.state.lg.settings
        supplied = body.token.get_secret_value().encode()
        matches = [name for name, key in (("viewer", settings.viewer_token),
                                         ("reviewer", settings.reviewer_token),
                                         ("admin", settings.admin_token))
                   if key and supplied and secrets.compare_digest(
                       supplied, key.get_secret_value().encode())]
        if len(matches) != 1:
            raise HTTPException(401)
        role = matches[0]
        now = time.monotonic()
        for sid, (_, end) in list(sessions.items()):
            if end <= now:
                del sessions[sid]
        record(request, role, "console.login")
        sessions.pop(session_id(request), None)
        token = secrets.token_urlsafe(32)
        sessions[sha256(token.encode()).hexdigest()] = (role, now + TTL)
        response.set_cookie(COOKIE, token, max_age=TTL, secure=True, httponly=True,
                            samesite="strict")
        return {"role": role}

    @router.post("/logout")
    async def logout(request: Request, response: Response, role: str = Depends(identify)) -> None:
        sessions.pop(session_id(request), None)
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        record(request, role, "console.logout")

    @router.get("/overview")
    def overview(request: Request, role: str = Depends(identify)) -> dict[str, Any]:
        return {"role": role, "forecasts": [
            vendor_forecast(v, request) for v in sorted(app.state.lg.policies)]}

    def at_least(minimum: str) -> Any:
        async def check(role: str = Depends(identify)) -> str:
            if RANK[role] < RANK[minimum]:
                raise HTTPException(403)
            return role
        return check

    @router.get("/audit")
    def audit(request: Request, role: str = Depends(at_least("admin"))) -> dict[str, Any]:
        return audit_verify(request)

    @router.get("/feed")
    def feed(request: Request, after: int = 0, limit: int = 100,
             role: str = Depends(at_least("viewer"))) -> dict[str, Any]:
        """Usage events newer than ``after``, oldest first; the client polls with the last id."""
        limit = max(1, min(limit, 500))
        with request.app.state.lg.sessions() as db:
            rows = db.execute(
                select(UsageEvent, Vendor.slug, VirtualKey.prefix)
                .outerjoin(Vendor, UsageEvent.vendor_id == Vendor.id)
                .outerjoin(VirtualKey, UsageEvent.virtual_key_id == VirtualKey.id)
                .where(UsageEvent.id > max(after, 0)).order_by(UsageEvent.id).limit(limit)).all()
            return {"events": [{**{c: getattr(e, c) for c in FEED_FIELDS},
                                "vendor": slug, "key_prefix": prefix}
                               for e, slug, prefix in rows]}

    @router.get("/keys")
    def keys(request: Request, role: str = Depends(at_least("reviewer"))) -> list[dict[str, Any]]:
        with request.app.state.lg.sessions() as db:
            return [_key_out(k) for k in db.scalars(select(VirtualKey).order_by(VirtualKey.id))]

    @router.post("/keys/{key_id}/revoke")
    def revoke(key_id: int, request: Request,
               role: str = Depends(at_least("admin"))) -> dict[str, Any]:
        out = revoke_key(key_id, request)
        record(request, role, f"console.key.revoke:{key_id}")
        return out

    app.include_router(router)
    dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/console", StaticFiles(directory=dist, html=True))
