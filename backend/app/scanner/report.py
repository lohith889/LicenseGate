"""Redacted scan reports and versioned baseline identifiers."""
import hashlib
import json
from collections import Counter
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, Field

from app.scanner.scan import Finding
from app.security.redaction import REDACTOR


class Result(Finding):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    severity: Literal["high", "medium", "low"]
    new: bool


class Report(BaseModel):
    version: Literal[1] = 1
    results: list[Result]

    def failed(self) -> bool:
        return any(r.new and r.severity == "high" for r in self.results)

    def handoff(self) -> dict[str, Any]:
        """LicenseGate-owned review format. Never include the original source bytes."""
        return {"schema": "licensegate.patch-review.v1", "review_required": True,
                "patches": [{"file": r.site.file, "fingerprint": r.fingerprint,
                             "rule": r.rule, "patch": r.patch.model_dump()}
                            for r in self.results if r.patch]}

    def sarif(self) -> dict[str, Any]:
        levels = {"high": "error", "medium": "warning", "low": "note"}
        results = []
        for r in self.results:
            results.append({
                "ruleId": r.rule, "level": levels[r.severity],
                "message": {"text": f"{r.rule} ({r.confidence}) for {r.vendor or r.service}"},
                "baselineState": "new" if r.new else "unchanged",
                "partialFingerprints": {"licensegate/v1": r.fingerprint},
                "properties": {"confidence": r.confidence, "clause": r.clause or "",
                               "byteColumn": r.site.column, "revision": r.revision or ""},
                "locations": [{"physicalLocation": {
                    "artifactLocation": {"uri": quote(r.site.file, safe="/")},
                    "region": {"startLine": r.site.line}}}],
            })
        rules = [{"id": rule} for rule in sorted({r.rule for r in self.results})]
        return {"version": "2.1.0", "runs": [{
            "tool": {"driver": {"name": "LicenseGate", "rules": rules}}, "results": results}]}


def build_report(findings: list[Finding], baseline: Report | None = None) -> Report:
    previous = {r.fingerprint for r in baseline.results} if baseline else set()
    counts: Counter[str] = Counter()
    results = []
    for finding in findings:
        f = Finding.model_validate_json(REDACTOR.redact(finding.model_dump_json()))
        # Do not depend on unrelated file edits or the order of other rules.
        key = json.dumps([f.service, f.rule, f.vendor, f.confidence, f.clause, f.vault_match,
                          f.site.model_dump(), f.definition.model_dump() if f.definition else None])
        if f.revision:
            key += ":" + f.revision
        counts[key] += 1
        digest = hashlib.sha256(f"v1:{key}:{counts[key]}".encode()).hexdigest()
        severity = {"unresolved": "low", "probable": "medium", "proven": "high"}[f.confidence]
        results.append(Result.model_validate({
            **f.model_dump(), "severity": severity, "fingerprint": digest,
            "new": digest not in previous}))
    return Report(results=results)
