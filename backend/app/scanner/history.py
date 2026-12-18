"""Read bounded, zero-context Git patches. No shell, checkout or source excerpts."""
import re
from typing import BinaryIO

from sqlalchemy import select

from app.db.models import Honeytoken, VirtualKey
from app.scanner.catalog import fingerprint, reviewed_catalog
from app.scanner.ir import Site
from app.scanner.scan import Finding
from app.security.honeytokens import digest
from app.security.redaction import DECOY_RE, REDACTOR, VIRTUAL_KEY_RE
from app.security.vault import hmac_hash
from app.state import LGState

MAX_BYTES = 8 * 1024 * 1024
MAX_COMMITS = 100
MAX_LINE = 65536
HUNK = re.compile(rb"@@ -\d+(?:,(\d{1,10}))? \+(\d{1,10})(?:,(\d{1,10}))? @@")
TOKEN = re.compile(r"[A-Za-z0-9_.-]{8,}")


def history(stream: BinaryIO, service: str, state: LGState) -> list[Finding]:
    catalog = reviewed_catalog(state)
    with state.sessions() as session:
        decoys = set(session.scalars(select(Honeytoken.digest)))
        virtual = set(session.scalars(select(VirtualKey.key_hash)))
    revision = ""
    file = ""
    total = commits = number = removed = added = 0
    results: list[Finding] = []
    while raw := stream.readline(MAX_LINE + 1):
        total += len(raw)
        if total > MAX_BYTES or len(raw) > MAX_LINE:
            raise ValueError("history size limit")
        raw = raw.rstrip(b"\r\n")
        if raw.startswith(b"\\ "):
            continue
        if removed or added:
            if raw.startswith(b"-") and removed:
                removed -= 1
                continue
            if raw.startswith(b" ") and removed and added:
                removed -= 1
                added -= 1
                number += 1
                continue
            if not raw.startswith(b"+") or not added:
                raise ValueError("incomplete history hunk")
            added -= 1
        elif number and raw.startswith((b"+", b"-", b" ")):
            raise ValueError("unexpected history line")
        if re.fullmatch(rb"(?:[a-f0-9]{40}|[a-f0-9]{64})", raw):
            commits += 1
            if commits > MAX_COMMITS:
                raise ValueError("history commit limit")
            revision = raw.decode()
            file, number = "", 0
        elif raw.startswith(b"diff --git "):
            file, number = "", 0
        elif not number and raw.startswith(b"+++ "):
            path = raw[4:].rstrip(b"\t").decode()
            if path == "/dev/null":
                continue
            if not path.startswith("b/") or ".." in path.split("/") or path.startswith("b//"):
                raise ValueError("unsupported history path")
            file = REDACTOR.redact(path[2:])
        elif match := HUNK.match(raw):
            removed = int(match[1] or b"1")
            number = int(match[2])
            added = int(match[3] or b"1")
            if not revision or (added and (not file or not number)):
                raise ValueError("invalid history hunk")
        elif raw.startswith(b"@@"):
            raise ValueError("unsupported history hunk")
        elif raw.startswith(b"+"):
            if not revision or not file or not number:
                raise ValueError("invalid history patch")
            line = raw[1:].decode("utf-8", errors="replace")
            for token in TOKEN.finditer(line):
                value = token.group()
                hashed = fingerprint(state.settings.key_hmac_secret, value)
                vendor = catalog.fingerprints.get(hashed)
                clause = "security.vendor_key"
                proven = bool(vendor)
                if DECOY_RE.fullmatch(value):
                    clause = "security.honeytoken"
                    proven = digest(state, value) in decoys
                elif VIRTUAL_KEY_RE.fullmatch(value):
                    clause = "security.virtual_key"
                    proven = hmac_hash(state.settings.key_hmac_secret.get_secret_value(),
                                       value) in virtual
                elif not vendor:
                    continue
                if len(results) >= 1000:
                    raise ValueError("history finding limit")
                results.append(Finding(
                    revision=revision, service=service, vendor=vendor, rule="credentials",
                    confidence="proven" if proven else "probable", vault_match=bool(vendor),
                    site=Site(file=file, line=number, column=len(line[:token.start()].encode())),
                    sha256="",
                    clause=clause))
            number += 1
    if removed or added:
        raise ValueError("incomplete history hunk")
    if not commits:
        raise ValueError("expected Git history")
    return results
