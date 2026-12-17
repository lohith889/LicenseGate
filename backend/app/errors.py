"""Error responses with stable codes. Messages never contain secrets."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException


class LGError(HTTPException):
    def __init__(self, status_code: int, code: str, message: str,
                 extra: dict[str, Any] | None = None) -> None:
        detail: dict[str, Any] = {"code": code, "message": message}
        if extra:
            detail.update(extra)
        super().__init__(status_code=status_code, detail=detail)
        self.code = code
