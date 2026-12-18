"""Export a reviewed runtime signal for a probe-disabled DriftPilot scan."""
import argparse
import ast
import re
from datetime import datetime
from pathlib import Path

import yaml
from sqlalchemy.orm import Session

from app.db.models import ComplianceFinding, UsageEvent, Vendor
from app.db.session import make_engine


def call_lines(source: str, slug: str, endpoint: str, method: str) -> list[int]:
    """Match literal TableTonight gate calls without importing the application."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "call" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "gate" and len(node.args) == 3):
            continue
        if any(kw.arg is None for kw in node.keywords):
            continue
        verb = next((kw.value for kw in node.keywords if kw.arg == "method"), ast.Constant("GET"))
        if not isinstance(verb, ast.Constant) or verb.value != method:
            continue
        vendor, path = node.args[1:]
        if (isinstance(vendor, ast.Constant) and vendor.value == slug
                and isinstance(path, ast.Constant) and isinstance(path.value, str)
                and "/" + path.value.lstrip("/") == endpoint):
            lines.append(node.lineno)
    return sorted(lines)


def export(db: Session, finding_id: int, usage_id: int, source: str) -> tuple[str, str]:
    finding = db.get(ComplianceFinding, finding_id)
    event = db.get(UsageEvent, usage_id)
    if (not finding or not event or not finding.vendor_id or finding.vendor_id != event.vendor_id
            or finding.source != "runtime" or finding.status != "open"
            or finding.rule_id not in {"UPSTREAM_DEPRECATION", "UPSTREAM_SUNSET"}):
        raise ValueError("Expected an open lifecycle finding and matching usage event")
    vendor = db.get(Vendor, finding.vendor_id)
    if (not vendor or not re.fullmatch(r"[a-z0-9_-]+", vendor.slug)
            or not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)+", event.endpoint)
            or event.method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}):
        raise ValueError("Endpoint needs manual review")
    ref = re.search(r"Usage event #([0-9]+)$", finding.evidence_redacted)
    if ref:
        if int(ref[1]) != event.id:
            raise ValueError("Wrong usage event")
        link = "recorded"
    else:
        # Older findings carry only the vendor and first-seen time.
        seen = datetime.fromisoformat(finding.first_seen)
        delta = (seen - datetime.fromisoformat(event.ts)).total_seconds()
        if not 0 <= delta <= 2:
            raise ValueError("No nearby usage event")
        link = "candidate only (same vendor within two seconds)"
    lines = call_lines(source, vendor.slug, event.endpoint, event.method)
    # A syntax-only projection for DriftPilot. Preserve original line numbers, never arguments.
    projection = [""] * (max(lines, default=0) + 1)
    route = f"/proxy/{vendor.slug}{event.endpoint}"
    for line in lines:
        projection[line - 1] = f'gate.request("{event.method}", "{route}")'
    projection[-1] = "# Generated scan index for apps/tabletonight/app.py. Do not run or patch."

    config = {"version": 1, "apis": {vendor.slug: {
        "base_url": "https://gate.lg.localhost:8443",
        "endpoints": [{"id": f"finding_{finding.id}", "method": event.method, "probe": False,
                       "path": route}]}},
        "code": {"paths": ["index"]}}
    return (f"# {finding.rule_id} finding {finding.id}, usage {event.id}, {link}\n"
            f"# LicenseGate literal matches in apps/tabletonight/app.py: {lines}\n"
            + yaml.safe_dump(config, sort_keys=False)), "\n".join(projection) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--finding", type=int, required=True)
    parser.add_argument("--usage", type=int, required=True)
    parser.add_argument("--db", type=Path, default=Path("licensegate.db"))
    parser.add_argument("--out", type=Path, required=True, help="new output directory")
    args = parser.parse_args()
    path = args.db.resolve(strict=True).as_uri()
    engine = make_engine(f"sqlite:///{path}?mode=ro&uri=true")
    try:
        with Session(engine) as db:
            source = Path("apps/tabletonight/app.py").read_text(encoding="utf-8")
            config, index = export(db, args.finding, args.usage, source)
            args.out.mkdir(parents=True, exist_ok=False)
            (args.out / "index").mkdir()
            (args.out / "index/app.py").write_text(index, encoding="utf-8")
            (args.out / "driftpilot.yaml").write_text(config, encoding="utf-8")
    except (OSError, ValueError, SyntaxError):
        parser.error("Check finding, usage, source and whether the output directory exists.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
