"""Resolve local source against a caller-supplied, trusted host catalog."""
import ast
import hashlib
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, SecretStr
from tree_sitter import Node

from app.scanner import javascript
from app.scanner.catalog import Catalog, fingerprint, reviewed_catalog
from app.scanner.flow import flows
from app.scanner.incremental import select_files
from app.scanner.inputs import SCRIPT, assignments, discover
from app.scanner.ir import Call, Sink, Site
from app.scanner.python import calls, index
from app.scanner.remediation import Patch, Suggestions
from app.scanner.rules import check
from app.state import LGState


class Finding(BaseModel):
    revision: str | None = None
    service: str
    site: Site
    sha256: str
    rule: Literal["bypass", "credentials", "unresolved", "cache_ttl", "ai_forwarding",
                  "pii", "secret_logging", "tls"]
    clause: str | None = None
    confidence: Literal["proven", "probable", "unresolved"]
    vendor: str | None = None
    definition: Site | None = None
    vault_match: bool = False
    patch: Patch | None = None


def scan_repository(root: Path | dict[str, str], service: str, state: LGState,
                    changed: set[str] | None = None) -> list[Finding]:
    return scan(root, service, reviewed_catalog(state), state.settings.key_hmac_secret, changed)


def scan(root: Path | dict[str, str], service: str, catalog: Catalog, secret: SecretStr,
         changed: set[str] | None = None) -> list[Finding]:
    modules: dict[str, ast.Module] = {}
    scripts: dict[str, Node] = {}
    files: dict[str, str] = {}
    hashes: dict[str, str] = {}
    definitions: dict[str, list[Site]] = {}
    matches: dict[tuple[str, int, str, str], bool] = {}
    linked: set[tuple[str, int, str, str]] = set()
    findings: list[Finding] = []
    literals: dict[str, dict[tuple[int, int], set[str]]] = {}
    suggestions: dict[str, Suggestions] = {}

    def unresolved(site: Site) -> None:
        findings.append(Finding(service=service, site=site, sha256=hashes[site.file],
                                rule="unresolved", confidence="unresolved"))

    for file, source in (discover(root) if isinstance(root, Path) else root.items()):
        hashes[file] = hashlib.sha256(source.encode()).hexdigest() if source is not None else ""
        if source is None:
            unresolved(Site(file=file, line=1, column=0))
        elif Path(file).suffix in SCRIPT:
            scripts[file] = javascript.parse(file, source)
            candidates = javascript.literals(scripts[file])
        elif file.endswith(".py"):
            module = file[:-3].replace("/", ".")
            try:
                modules[module] = ast.parse(source)
                files[module] = file
            except (SyntaxError, ValueError, RecursionError):
                unresolved(Site(file=file, line=1, column=0))
                continue
            suggestions[file] = Suggestions(modules[module], source.encode(), hashes[file])
            candidates = [(n.value, n.lineno, "", n.col_offset) for n in ast.walk(modules[module])
                          if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        else:
            candidates = []
            try:
                for key, value, line in assignments(file, source):
                    definitions.setdefault(key, []).append(Site(file=file, line=line, column=0))
                    candidates.append((value, line, key, -1))
                    if key in catalog.env and value and not value.startswith(("$", "{{")):
                        matches[file, line, catalog.env[key], key] = False
            except (ValueError, RecursionError, yaml.YAMLError):
                unresolved(Site(file=file, line=1, column=0))
        for value, line, key, column in candidates:
            for token in {value, *re.findall(r"[\w.-]{8,}", value)}:
                if owner := catalog.fingerprints.get(fingerprint(secret, token)):
                    matches[file, line, owner, key] = True
                    literals.setdefault(file, {}).setdefault((line, column), set()).add(owner)
                for prefix, slug in catalog.prefixes.items():
                    if token.startswith(prefix) and len(token) >= len(prefix) + 12:
                        matches.setdefault((file, line, slug, key), False)
                        literals.setdefault(file, {}).setdefault((line, column), set()).add(slug)

    def report(file: str, facts: list[Call], sinks: list[Sink]) -> None:
        edits = suggestions.get(file)
        try:
            for call in facts:
                try:
                    host = urlsplit(call.url).hostname if call.url else None
                except ValueError:
                    host = None
                if not host and not call.sdk:
                    unresolved(call.site)
                    continue
                vendor = call.sdk or catalog.hosts.get((host or "").lower().rstrip("."))
                if not vendor:
                    continue
                sites = [(ref, site) for ref in sorted(call.variables)
                         for site in definitions.get(ref, [])]
                definition = sites[0][1] if len(sites) == len(call.variables) == 1 else None
                confirmed = False
                if definition:
                    location = (definition.file, definition.line, vendor, sites[0][0])
                    confirmed = matches.get(location, False)
                    linked.add(location)
                patch = (edits.suggest(call.site.line, call.site.column, vendor, host)
                         if edits and host else None)
                findings.append(Finding(service=service, site=call.site, sha256=hashes[file],
                                        patch=patch,
                                        rule="bypass", vendor=vendor, confidence="proven",
                                        definition=definition, vault_match=confirmed))
                if call.variables and not definition:
                    unresolved(call.site)
            for sink in sinks:
                for issue in check(sink, catalog.invariants):
                    src = issue.source
                    origin = Site(file=file, line=src.line, column=src.column) if src else None
                    patch = (edits.suggest(sink.site.line, sink.site.column, issue.vendor, "",
                                           issue.cap)
                             if edits and issue.cap and issue.vendor and len(sink.sources) == 1
                             else None)
                    findings.append(Finding.model_validate({
                        "patch": patch,
                        "service": service, "site": sink.site, "sha256": hashes[file],
                        "rule": issue.rule, "clause": issue.clause, "vendor": issue.vendor,
                        "definition": origin, "confidence": "unresolved" if issue.uncertain
                        else "probable" if issue.rule in {"pii", "secret_logging"} else "proven",
                    }))
        except (ValueError, RecursionError):
            unresolved(Site(file=file, line=1, column=0))

    selection = select_files(changed, modules, files, scripts) if changed is not None else None
    # Removing a caller can expose a previously linked config credential.
    if changed and any(key for _, _, _, key in matches):
        selection = None
    rounds = min(4, len(scripts))
    if selection:
        affected, required = selection
        modules = {m: t for m, t in modules.items() if files[m] in required}
        scripts = {f: t for f, t in scripts.items() if f in required}
    exports = index(modules)
    for module, tree in modules.items():
        file = files[module]
        if selection and file not in affected:
            continue
        try:
            facts = list(calls(file, tree, exports, catalog.clients))
            report(file, facts, flows(file, tree, exports, facts, catalog, literals.get(file, {})))
        except (ValueError, RecursionError):
            unresolved(Site(file=file, line=1, column=0))
    analyses: dict[str, javascript.Analysis] = {}
    for _ in range(rounds):
        for file, root_node in scripts.items():
            try:
                analyses[file] = javascript.analyze(
                    file, root_node, catalog, literals.get(file, {}), analyses)
            except (ValueError, RecursionError):
                analyses.pop(file, None)
    for file in scripts:
        if file in analyses:
            report(file, analyses[file].calls, analyses[file].sinks)
        else:
            unresolved(Site(file=file, line=1, column=0))
    for (file, line, vendor, key), verified in sorted(matches.items()):
        if (file, line, vendor, key) not in linked:
            findings.append(Finding(service=service, site=Site(file=file, line=line, column=0),
                                    sha256=hashes[file], rule="credentials", vendor=vendor,
                                    confidence="proven" if verified else "probable",
                                    vault_match=verified))
    if selection:
        return [f for f in findings if f.site.file in affected]
    return findings
