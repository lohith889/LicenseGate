"""Local scanner. Never read connection settings from the repository under analysis."""
import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import warnings
from pathlib import Path

import yaml
from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.scanner.catalog import Catalog
from app.scanner.history import history
from app.scanner.incremental import paths
from app.scanner.intake import MAX_ARCHIVE, archive_files, github_zip
from app.scanner.report import Report, Result, build_report
from app.scanner.scan import Finding, scan, scan_repository
from app.security.vault import Vault, VaultError
from app.state import LGState, default_client_factory


def sandbox_patch(result: Result, gate: str) -> str | None:
    patch = result.patch
    if not patch or result.rule != "bypass":
        return None
    patch.edits[0].replacement = f"{gate}/proxy/{result.vendor}"
    patch.edits[1].replacement = (
        ', headers={"X-LG-Key": os.environ["LG_VIRTUAL_KEY"]}, allow_redirects=False'
        ', verify=os.environ.get("LG_CA_BUNDLE") or True')
    identity = result.fingerprint + patch.model_dump_json()
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


def apply_local(root: Path, result: Result) -> None:
    root = root.resolve(strict=True)
    target = root / result.site.file
    if (not result.patch or not target.is_relative_to(root)
            or target.resolve(strict=True) != target or target.suffix != ".py"
            or not target.is_file() or target.stat().st_nlink != 1):
        raise ValueError("unsafe edit")
    original = target.read_bytes()
    updated = result.patch.preview(original)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        pending.write_bytes(updated)
        pending.chmod(target.stat().st_mode & 0o777)
        if target.read_bytes() != original:
            raise ValueError("source changed")
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


class ScannerSettings(Settings):
    model_config = SettingsConfigDict(env_file=None)


def reviewed(root: Path | dict[str, str], service: str, database: Path,
             changed: set[str] | None, history_mode: bool = False) -> list[Finding]:
    path = database.resolve(strict=True)
    if not path.is_file() or (isinstance(root, Path) and path.is_relative_to(root.resolve())):
        raise ValueError("expected an external database")
    url = f"sqlite:///{path.as_uri()}?mode=ro&uri=true"
    settings = ScannerSettings(
        database_url=url, admin_token=SecretStr(secrets.token_urlsafe(32)),
        master_key=SecretStr(os.environ["LG_MASTER_KEY"]),
        key_hmac_secret=SecretStr(os.environ["LG_KEY_HMAC_SECRET"]))
    if not settings.key_hmac_secret.get_secret_value():
        raise ValueError("missing fingerprint secret")
    engine = make_engine(url)
    try:
        state = LGState(settings, make_sessionmaker(engine),
                        Vault(settings.master_key.get_secret_value()), default_client_factory)
        if history_mode:
            return history(sys.stdin.buffer, service, state)
        return scan_repository(root, service, state, changed)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    if args_in[:1] == ["policy"]:
        from app.compiler.proposals import main as policy_main

        return policy_main(args_in[1:])
    if args_in[:1] and args_in[0] in {"login", "init", "dev"}:
        from app.devcli import main as dev_main

        return dev_main(args_in)
    parser = argparse.ArgumentParser(prog="lg")
    cmd = parser.add_subparsers(required=True).add_parser("scan")
    cmd.add_argument("root")
    source = cmd.add_mutually_exclusive_group()
    source.add_argument("--zip", action="store_true")
    source.add_argument("--history-stdin", action="store_true")
    source.add_argument("--revision", help="40-character GitHub commit SHA")
    cmd.add_argument("--service", required=True)
    mode = cmd.add_mutually_exclusive_group(required=True)
    mode.add_argument("--host", action="append", metavar="VENDOR=HOST")
    mode.add_argument("--reviewed-db", type=Path, metavar="SQLITE")
    cmd.add_argument("--format", choices=("json", "sarif", "handoff", "text"), default="json")
    cmd.add_argument("--sandbox-gate", choices=("https://localhost:8443",
                                               "https://gate.lg.localhost:8443"))
    cmd.add_argument("--apply", metavar="REVIEW_ID")
    cmd.add_argument("--baseline", type=Path, help="trusted prior JSON report")
    cmd.add_argument("--fail-on-new-high", action="store_true")
    cmd.add_argument("--diff-stdin", action="store_true", help="read git diff --name-only -z")
    args = parser.parse_args(argv)
    if args.apply is not None and not args.sandbox_gate:
        parser.error("--apply requires --sandbox-gate")
    if args.sandbox_gate and (args.zip or args.revision or args.reviewed_db or args.diff_stdin
                              or args.format != "text"):
        parser.error("sandbox suggestions require a local --host scan with --format text")
    if args.history_stdin and (not args.reviewed_db or args.diff_stdin or args.format == "handoff"):
        parser.error("history requires --reviewed-db and JSON or SARIF without --diff-stdin")
    try:
        changed = paths(sys.stdin.buffer.read()) if args.diff_stdin else None
        root: Path | dict[str, str] = Path(args.root)
        if args.zip:
            with Path(args.root).open("rb") as stream:
                root = archive_files(stream.read(MAX_ARCHIVE + 1))
        elif args.revision is not None:
            root = archive_files(asyncio.run(github_zip(args.root, args.revision)))
        baseline = Report.model_validate_json(args.baseline.read_bytes()) if args.baseline else None
        with warnings.catch_warnings():
            # Parser warnings can include lines of source.
            warnings.simplefilter("ignore", SyntaxWarning)
            if args.reviewed_db:
                findings = reviewed(root, args.service, args.reviewed_db, changed,
                                    args.history_stdin)
            else:
                hosts: dict[str, str] = {}
                for item in args.host:
                    vendor, _, host = item.lower().partition("=")
                    if (not re.fullmatch(r"[a-z0-9_-]+", vendor)
                            or not re.fullmatch(r"[a-z0-9.-]+", host)
                            or hosts.setdefault(host, vendor) != vendor):
                        raise ValueError("invalid host mapping")
                findings = scan(root, args.service, Catalog(hosts=hosts),
                                SecretStr(secrets.token_hex(32)), changed)
        report = build_report(findings, baseline)
        if args.apply is not None:
            if not isinstance(root, Path) or not args.apply:
                raise ValueError("invalid review ID")
            selected, = [r for r in report.results if sandbox_patch(r, args.sandbox_gate)
                         == args.apply]
            apply_local(root, selected)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                report = build_report(scan(root, args.service, Catalog(hosts=hosts),
                                           SecretStr(secrets.token_hex(32))), baseline)
        if args.format == "text":
            for result in report.results:
                site = result.site
                print(f"{json.dumps(site.file)}:{site.line}:{site.column + 1} "
                      f"{result.rule} {result.vendor or ''} ({result.severity})")
                if args.sandbox_gate:
                    review = sandbox_patch(result, args.sandbox_gate)
                    if review and result.patch:
                        for edit in result.patch.edits:
                            print(f"  bytes {edit.start}-{edit.end}: {edit.replacement}")
                        print(f"  To apply and rescan, repeat with --apply {review}")
            print(f"{len(report.results)} findings")
            return int(args.fail_on_new_high and report.failed())
        render = {"json": report.model_dump, "sarif": report.sarif, "handoff": report.handoff}
        print(json.dumps(render[args.format]()))
        return int(args.fail_on_new_high and report.failed())
    except (KeyError, ValueError, OSError, SQLAlchemyError, VaultError, yaml.YAMLError,
            RecursionError):
        print("Scan failed. Check paths, catalog, baseline and credentials.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
