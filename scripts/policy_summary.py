"""Render author-supplied aggregates only. The reviewer API independently replays usage."""
import sys
from pathlib import Path

from app.compiler.proposals import Packet


def summary(base: Path, head: Path) -> str:
    for root in (base, head):
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise ValueError
    lines = ["## Policy review required", "",
             "Author-supplied 24-hour replay. Recompute locally before approval.",
             "Cache hits, failover, model downgrade and upstream 429 history are excluded."]
    for path in sorted(head.iterdir()) if head.exists() else []:
        old = base / path.name
        if (path.is_symlink() or old.is_symlink() or not path.is_file()
                or path.stat().st_size > 4096):
            raise ValueError
        raw = path.read_bytes()
        if old.is_file() and old.read_bytes() == raw:
            continue
        p = Packet.model_validate_json(raw)
        if (path.name != f"{p.vendor}.json" or not p.requests
                or max(p.would_refuse, p.actually_refused, p.decisions_that_change) > p.requests):
            raise ValueError
        lines.append(f"- {p.vendor} v{p.base_version}, proposed daily allowance {p.daily}. "
                     f"Requests {p.requests}, actual refusals {p.actually_refused}, "
                     f"simulated refusals {p.would_refuse}, changed {p.decisions_that_change}, "
                     f"truncated {p.truncated}.")
    if len(lines) == 4:
        lines.append("No new proposals. Removing a file does not retire an active policy.")
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        print(summary(Path("trusted/policies"), Path("candidate/policies")))
    except (ValueError, OSError):
        sys.exit("Invalid proposal packet. Regenerate with lg policy diff --pr.")
