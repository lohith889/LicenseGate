from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import delete, update

from app.audit.chain import GENESIS, append_audit, append_usage, verify_chain
from app.db.models import AuditEntry, UsageEvent
from app.db.session import init_db, make_engine, make_sessionmaker, utcnow_iso
from app.errors import LGError
from app.registry import VendorIn, validate_vendor


@pytest.fixture
def sessions(tmp_path: Path):  # type: ignore[no-untyped-def]
    engine = make_engine(f"sqlite:///{tmp_path / 'chain.db'}")
    init_db(engine)
    return make_sessionmaker(engine)


def _usage(i: int) -> dict[str, object]:
    return {"ts": utcnow_iso(), "request_id": f"r{i}", "vendor_id": None, "virtual_key_id": None,
            "team": "t", "service": "s", "env": "prod", "method": "GET", "endpoint": "/x",
            "status_code": 200, "latency_ms": 5, "outcome": "forwarded"}


def test_chain_links_and_verifies(sessions) -> None:  # type: ignore[no-untyped-def]
    with sessions() as s:
        first = append_audit(s, actor="a", action="x", target="t1", details={"n": 1})
        second = append_audit(s, actor="a", action="x", target="t2")
        for i in range(3):
            append_usage(s, _usage(i))
        assert first.prev_hash == GENESIS
        assert second.prev_hash == first.entry_hash
        report = verify_chain(s, AuditEntry)
        assert report.ok and report.rows == 2 and report.head == second.entry_hash
        assert verify_chain(s, UsageEvent).ok


def test_tampering_is_detected(sessions) -> None:  # type: ignore[no-untyped-def]
    with sessions() as s:
        for i in range(3):
            append_audit(s, actor="a", action="x", target=f"t{i}")
        s.execute(update(AuditEntry).where(AuditEntry.id == 2).values(target="edited"))
        s.commit()
        report = verify_chain(s, AuditEntry)
        assert not report.ok and report.first_bad_id == 2


def test_deletion_is_detected(sessions) -> None:  # type: ignore[no-untyped-def]
    with sessions() as s:
        for i in range(3):
            append_usage(s, _usage(i))
        s.execute(delete(UsageEvent).where(UsageEvent.id == 2))
        s.commit()
        report = verify_chain(s, UsageEvent)
        assert not report.ok and report.first_bad_id == 3


@pytest.mark.parametrize("vendor,code", [
    ({"slug": "x", "base_url": "http://api.example.com"}, "LG-E105"),
    ({"slug": "x", "base_url": "https://user:pw@api.example.com"}, "LG-E105"),
    ({"slug": "x", "base_url": "https://api.example.com/?k=1"}, "LG-E105"),
    ({"slug": "x", "base_url": "ftp://api.example.com"}, "LG-E105"),
    ({"slug": "x", "base_url": "https://api.example.com", "min_tls": "1.0"}, "LG-E106"),
    ({"slug": "x", "base_url": "https://api.example.com", "auth_style": "header"}, "LG-E108"),
    ({"slug": "x", "base_url": "https://api.example.com", "auth_style": "query",
      "api_key": "abcdef"}, "LG-E108"),
    ({"slug": "x", "base_url": "https://api.example.com", "auth_style": "basic",
      "api_key": "abcdef"}, "LG-E108"),
])
def test_registration_rules(vendor: dict[str, str], code: str) -> None:
    with pytest.raises(LGError) as err:
        validate_vendor(VendorIn(**vendor))
    assert err.value.code == code


def test_valid_vendor_passes_and_pins_normalize() -> None:
    v = VendorIn(slug="geoapify", base_url="https://api.geoapify.com", auth_style="query",
                 auth_name="apiKey", api_key="abcdef", pin_sha256=["AB" * 32])
    validate_vendor(v)
    assert v.pin_sha256 == ["ab" * 32]


def test_bad_pin_format_rejected() -> None:
    with pytest.raises(ValueError):
        VendorIn(slug="x", base_url="https://a.example.com", pin_sha256=["nothex"])
