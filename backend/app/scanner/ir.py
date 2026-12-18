"""Internal call facts. Only redacted findings cross the reporting boundary."""
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel


class Site(BaseModel):
    file: str
    line: int
    column: int


@dataclass(repr=False)
class Call:
    site: Site
    url: str | None
    variables: set[str]
    sdk: str | None = None
    end: tuple[int | None, int | None] | None = None


@dataclass(frozen=True, repr=False)
class Source:
    kind: Literal["response", "pii", "secret"]
    line: int
    column: int
    vendor: str | None = None
    path: str = ""


@dataclass(repr=False)
class Sink:
    site: Site
    kind: Literal["cache", "ai", "outbound", "log", "tls", "unknown"]
    sources: set[Source]
    target: str | None = None
    # Seconds, infinity for persistent storage, None for unknown lifetime.
    ttl: float | None = None
    uncertain: bool = False
