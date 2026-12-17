# LicenseGate

Active external API governance: vendor contracts become human-approved, vendor-specific policies; an egress proxy enforces them; scanners and runtime audits find violations; a console shows and controls everything.

- **What to build:** [PLAN.md](PLAN.md)
- **Rules for contributors and agents:** [AGENTS.md](AGENTS.md)
- **Where the build is now:** [PROGRESS.md](PROGRESS.md)

## Quick start (Windows PowerShell)
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python scripts\gen_env.py
.venv\Scripts\python scripts\make_local_ca.py
.venv\Scripts\python -m pytest -q
.venv\Scripts\python scripts\run_gate.py --cert deploy\ca\gate.lg.localhost.pem --key deploy\ca\gate.lg.localhost-key.pem
```
Network tests (`-m network`) call real public hosts. Secrets live only in `.env` and `deploy/ca/`, both gitignored.
