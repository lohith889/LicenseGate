"""Policy checks over language-independent source and sink facts."""
from collections.abc import Iterator
from fnmatch import fnmatch
from typing import NamedTuple

from app.compiler.schema import Invariants
from app.scanner.ir import Sink, Source


class Issue(NamedTuple):
    rule: str
    vendor: str | None
    clause: str
    source: Source | None = None
    uncertain: bool = False
    cap: int | None = None


def check(sink: Sink, policies: dict[str, Invariants]) -> Iterator[Issue]:
    if sink.kind == "unknown":
        yield Issue("unresolved", sink.target, "analysis.unresolved_flow", uncertain=True)
    if sink.kind == "tls":
        yield Issue("tls", sink.target, "legal_invariants.transport", uncertain=sink.uncertain)
    for src in sorted(sink.sources, key=lambda s: (s.line, s.column, s.kind, s.vendor or "")):
        if src.kind == "secret" and sink.kind == "log":
            yield Issue("secret_logging", src.vendor, "security.secrets", src)
        if src.kind == "secret" and sink.kind in {"outbound", "ai"} and src.vendor:
            if src.vendor != sink.target:
                yield Issue("credentials", src.vendor, "security.vendor_scope", src)
        if src.kind == "pii" and sink.kind in {"ai", "outbound"}:
            target = policies.get(sink.target or "")
            if target is None or not target.pii_allowed:
                yield Issue("pii", sink.target, "legal_invariants.pii_allowed", src,
                            target is None)
        if src.kind != "response":
            continue
        policy = policies.get(src.vendor or "")
        if sink.kind == "ai" and (not policy or not policy.allow_ai_forwarding):
            yield Issue("ai_forwarding", src.vendor, "legal_invariants.allow_ai_forwarding",
                        src, policy is None)
        if sink.kind == "cache":
            clause = "legal_invariants.max_cache_ttl_seconds"
            if policy is None:
                yield Issue("cache_ttl", src.vendor, clause, src, True)
                continue
            cap = policy.max_cache_ttl_seconds
            for pattern, override in policy.endpoint_overrides.items():
                if (fnmatch("/" + src.path.lstrip("/"), pattern)
                        and override.max_cache_ttl_seconds < cap):
                    cap = override.max_cache_ttl_seconds
                    clause = "legal_invariants.endpoint_overrides.max_cache_ttl_seconds"
            if cap == 0 or sink.ttl is None or sink.ttl > cap:
                yield Issue("cache_ttl", src.vendor, clause, src, cap > 0 and sink.ttl is None, cap)
