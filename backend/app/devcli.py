"""Developer commands: ``lg login``, ``lg init``, ``lg dev``.

The developer token is read from the LG_DEV_TOKEN environment variable and is never written to
disk. ``lg init`` stores only a sandbox virtual key (capped, expiring, never used on the vendor
meters) in ``.lg/sandbox.env``, which is added to .gitignore. No vendor key ever reaches the laptop.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from app.security.http_client import TransportPolicy, make_client

CONFIG = Path.home() / ".licensegate" / "config.json"
SANDBOX = Path(".lg") / "sandbox.env"


def _load() -> dict[str, str]:
    if not CONFIG.is_file():
        raise SystemExit("not logged in: run `lg login --gate-url https://...` first")
    data: dict[str, str] = json.loads(CONFIG.read_text(encoding="utf-8"))
    return data


def login(gate_url: str, ca: str | None) -> int:
    if not gate_url.startswith("https://"):
        raise SystemExit("the gate URL must start with https:// (TLS is never optional)")
    if ca is not None and not Path(ca).is_file():
        raise SystemExit(f"CA bundle not found: {ca}")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"gate_url": gate_url.rstrip("/"),
                                  "ca": str(Path(ca).resolve()) if ca else ""}), encoding="utf-8")
    print(f"saved {CONFIG} (gate {gate_url}); set LG_DEV_TOKEN in your environment for `lg init`")
    return 0


async def _issue(cfg: dict[str, str], token: str, team: str, service: str) -> dict[str, object]:
    policy = TransportPolicy(ca_bundle=cfg["ca"] or None)
    async with make_client(policy) as client:
        reply = await client.post(cfg["gate_url"] + "/api/dev/sandbox-key",
                                  json={"team": team, "service": service},
                                  headers={"authorization": f"Bearer {token}"})
    if reply.status_code != 201:
        code = ""
        try:
            code = str(reply.json().get("error", {}).get("code", ""))
        except ValueError:
            pass
        raise SystemExit(f"sandbox key refused: HTTP {reply.status_code} {code}")
    data: dict[str, object] = reply.json()
    return data


def _ignore_lg_dir() -> None:
    ignore = Path(".gitignore")
    text = ignore.read_text(encoding="utf-8") if ignore.is_file() else ""
    if ".lg/" not in text.split():
        ignore.write_text(text + ("" if text.endswith("\n") or not text else "\n") + ".lg/\n",
                          encoding="utf-8")


def init(team: str, service: str) -> int:
    token = os.environ.get("LG_DEV_TOKEN", "")
    if not token:
        raise SystemExit("set LG_DEV_TOKEN to your developer token first")
    cfg = _load()
    out = asyncio.run(_issue(cfg, token, team, service))
    SANDBOX.parent.mkdir(exist_ok=True)
    SANDBOX.write_text(f"LG_GATE_URL={cfg['gate_url']}\nLG_CA_BUNDLE={cfg['ca']}\n"
                       f"LG_VIRTUAL_KEY={out['key']}\n", encoding="utf-8")
    _ignore_lg_dir()
    print(f"sandbox key {out['prefix']} saved to {SANDBOX} (env dev, "
          f"{out['daily_request_cap']} requests/day, expires {out['expires_at']})")
    return 0


def dev(command: list[str]) -> int:
    if not SANDBOX.is_file():
        raise SystemExit("no sandbox key: run `lg init --team T --service S` first")
    env = dict(os.environ)
    for line in SANDBOX.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.startswith("LG_"):
            env[name] = value
    if not command:
        raise SystemExit("usage: lg dev -- <command> [args...]")
    return subprocess.call(command, env=env)  # noqa: S603  (no shell; the user's own command)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="lg")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("login")
    p.add_argument("--gate-url", required=True)
    p.add_argument("--ca", help="CA bundle file for a local CA")
    p = sub.add_parser("init")
    p.add_argument("--team", required=True)
    p.add_argument("--service", required=True)
    p = sub.add_parser("dev")
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.cmd == "login":
        return login(args.gate_url, args.ca)
    if args.cmd == "init":
        return init(args.team, args.service)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    return dev(command)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
