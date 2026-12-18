"""Offline quota scenarios for TableTonight PRs. Never import the candidate."""
import argparse
import ast
import warnings
from collections import Counter
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, PositiveInt, StringConstraints, TypeAdapter

from app.scanner.inputs import discover


class Quota(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: PositiveInt
    daily: PositiveInt | None = None
    monthly: PositiveInt | None = None


Vendor = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,64}$")]
QUOTAS = TypeAdapter(dict[Vendor, Quota]).validate_json(
    Path(__file__).with_name("request_quotas.json").read_bytes())
Site = tuple[str, str, str, str]


def literal(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def sites(root: Path) -> tuple[Counter[Site], int]:
    counts: Counter[Site] = Counter()
    skipped = 0
    target = root.resolve(strict=True) / "apps" / "tabletonight"
    if target.resolve() != target:
        return counts, 1
    if not target.exists():
        return counts, 0
    for file, source in discover(target):
        if source is None:
            if file.endswith(".py") or not Path(file).suffix:
                skipped += 1
            continue
        if not file.endswith(".py"):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(source)
        except (SyntaxError, RecursionError, ValueError):
            skipped += 1
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "call" and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "gate"):
                continue
            args = dict(zip(("role", "vendor", "path"), node.args, strict=False))
            args.update({kw.arg: kw.value for kw in node.keywords if kw.arg})
            slug = literal(args.get("vendor"))
            vendor = slug if slug and slug in QUOTAS else "unresolved"
            method = literal(args.get("method", ast.Constant("GET")))
            counts[vendor, file, method or "?", literal(args.get("path")) or "?"] += 1
    return counts, skipped


def share(requests: int, limit: int | None) -> str:
    if limit is None:
        return "unknown"
    if not requests:
        return "0%"
    return f"{requests * 100 / limit:+.3g}%"


def estimate(base: Path, head: Path, runs: int = 100) -> str:
    if not 1 <= runs <= 1_000_000:
        raise ValueError("Choose 1 to 1,000,000 daily executions")
    before, old_skips = sites(base)
    after, new_skips = sites(head)
    added, removed = after - before, before - after
    lines = ["### LicenseGate quota impact", ""]
    if old_skips or new_skips:
        return ("### LicenseGate quota impact\n\nIncomplete scan. "
                f"Skipped {old_skips} base and {new_skips} proposed paths. "
                "Estimate withheld to avoid counting unreadable calls as removals.")
    if not added and not removed:
        return "\n".join([*lines, "No detected changes to TableTonight Python gate.call sites."])
    lines += [f"Scenario assuming {runs:,} executions per site per day, one request each.",
              "Percentages use the base branch policy snapshot and a 30-day month.", "",
              "| Vendor | Added | Removed | Net requests/day | Daily change | Monthly change |",
              "|---|---:|---:|---:|---:|---:|"]
    for vendor in sorted({site[0] for site in added | removed}):
        plus = sum(n for site, n in added.items() if site[0] == vendor)
        minus = sum(n for site, n in removed.items() if site[0] == vendor)
        delta = (plus - minus) * runs
        q = QUOTAS.get(vendor)
        label = f"{vendor} (policy v{q.version})" if q else "Unknown or dynamic vendor"
        lines.append(f"| {label} | {plus} | {minus} | {delta:+,} | "
                     f"{share(delta, q.daily if q else None)} | "
                     f"{share(delta * 30, q.monthly if q else None)} |")
    lines += ["", "Python gate.call sites only. Actual traffic depends on loops, branches, "
              "cache hits and retries. Excludes shared limits, credit weights and dollar charges."]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--runs-per-day", type=int, default=100)
    args = parser.parse_args()
    print(estimate(args.base, args.candidate, args.runs_per_day))
