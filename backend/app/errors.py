"""Error responses with stable codes. Messages never contain secrets."""

from __future__ import annotations

from fastapi import HTTPException


class LGError(HTTPException):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code=status_code, detail={"code": code, "message": message})
        self.code = code
