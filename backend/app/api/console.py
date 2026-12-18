import secrets
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, select

from app.api.admin import _key_out, audit_verify, revoke_key, vendor_forecast
from app.api.console_ops import install_ops
from app.audit.chain import append_audit
from app.db.models import ConsoleSession, UsageEvent, Vendor, VirtualKey

COOKIE = "__Host-lg-console"
TTL = 1800
MAX_FAILURES = 5
LOCKOUT = 300
RANK = {"viewer": 1, "reviewer": 2, "admin": 3}
FEED_FIELDS = ("id", "ts", "request_id", "team", "service", "env", "method", "endpoint",
               "status_code", "latency_ms", "outcome")


class Login(BaseModel):
    token: SecretStr
    name: str = Field(default="", max_length=32, pattern=r"^[A-Za-z0-9._-]*$")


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
    failures: dict[str, list[float]] = {}
    router = APIRouter(prefix="/api/console", dependencies=[Depends(secure)])

    def identify(request: Request) -> str:
        with app.state.lg.sessions() as db:
            row = db.get(ConsoleSession, session_id(request))
            if row is None or row.expires_at <= time.time():
                if row is not None:
                    db.delete(row)
                    db.commit()
                raise HTTPException(401)
            request.state.actor = f"{row.role}:{row.name or 'anonymous'}"
            return row.role

    @router.post("/login")
    def login(body: Login, request: Request, response: Response) -> dict[str, str]:
        settings = app.state.lg.settings
        who = request.client.host if request.client else "?"
        recent = [t for t in failures.get(who, []) if t > time.time() - LOCKOUT]
        failures[who] = recent
        if len(recent) >= MAX_FAILURES:
            raise HTTPException(429, headers={"Retry-After": str(LOCKOUT)})
        supplied = body.token.get_secret_value().encode()
        matches = [name for name, key in (("viewer", settings.viewer_token),
                                         ("reviewer", settings.reviewer_token),
                                         ("admin", settings.admin_token))
                   if key and supplied and secrets.compare_digest(
                       supplied, key.get_secret_value().encode())]
        if len(matches) != 1:
            failures[who].append(time.time())
            raise HTTPException(401)
        failures.pop(who, None)
        role = matches[0]
        now = time.time()
        record(request, f"{role}:{body.name or 'anonymous'}", "console.login")
        token = secrets.token_urlsafe(32)
        with app.state.lg.sessions() as db:
            db.execute(delete(ConsoleSession).where(ConsoleSession.expires_at <= now))
            db.execute(delete(ConsoleSession).where(ConsoleSession.sid_hash == session_id(request)))
            db.add(ConsoleSession(sid_hash=sha256(token.encode()).hexdigest(), role=role,
                                  name=body.name, expires_at=now + TTL))
            db.commit()
        response.set_cookie(COOKIE, token, max_age=TTL, secure=True, httponly=True,
                            samesite="strict")
        return {"role": role}

    @router.post("/logout")
    def logout(request: Request, response: Response, role: str = Depends(identify)) -> None:
        with app.state.lg.sessions() as db:
            db.execute(delete(ConsoleSession).where(ConsoleSession.sid_hash == session_id(request)))
            db.commit()
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        record(request, request.state.actor, "console.logout")

    @router.get("/overview")
    def overview(request: Request, role: str = Depends(identify)) -> dict[str, Any]:
        return {"role": role, "forecasts": [
            vendor_forecast(v, request) for v in sorted(app.state.lg.policies)]}

    def at_least(minimum: str) -> Any:
        def check(role: str = Depends(identify)) -> str:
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
        show_key_id = role in ("admin", "reviewer")
        with request.app.state.lg.sessions() as db:
            rows = db.execute(
                select(UsageEvent, Vendor.slug, VirtualKey.prefix, VirtualKey.key_hash)
                .outerjoin(Vendor, UsageEvent.vendor_id == Vendor.id)
                .outerjoin(VirtualKey, UsageEvent.virtual_key_id == VirtualKey.id)
                .where(UsageEvent.id > max(after, 0)).order_by(UsageEvent.id).limit(limit)).all()
            return {"events": [{**{c: getattr(e, c) for c in FEED_FIELDS},
                                "vendor": slug, "key_prefix": prefix,
                                **({"key_id": e.virtual_key_id,
                                    "key_tag": sha256(("flow:" + digest).encode()).hexdigest()[:8]
                                    if digest else None} if show_key_id else {})}
                               for e, slug, prefix, digest in rows]}

    @router.get("/keys")
    def keys(request: Request, role: str = Depends(at_least("reviewer"))) -> list[dict[str, Any]]:
        with request.app.state.lg.sessions() as db:
            return [_key_out(k) for k in db.scalars(select(VirtualKey).order_by(VirtualKey.id))]

    @router.post("/keys/{key_id}/revoke")
    def revoke(key_id: int, request: Request,
               role: str = Depends(at_least("admin"))) -> dict[str, Any]:
        out = revoke_key(key_id, request)
        return out

    install_ops(router, at_least)
    app.include_router(router)
    dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/console", StaticFiles(directory=dist, html=True))
