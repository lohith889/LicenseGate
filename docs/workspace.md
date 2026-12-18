# Workspace layout

| Path | Purpose |
| --- | --- |
| `backend/` | LicenseGate API, compiler, proxy, scanner and data models |
| `apps/tabletonight/` | Reference application and static assets |
| `frontend/` | Console source, package lock and local production build |
| `scripts/` | Startup, maintenance, verification and review utilities |
| `tests/` | Automated tests, fixtures and test-only vendor doubles |
| `deploy/` | Deployment configuration and local certificates |
| `docs/evidence/` | Measured results and acceptance records |
| `docs/examples/` | Example policy proposals |
| `docs/archive/local/` | Ignored historical documents |
| `vendor_docs/` | Ignored vendor source documents |
| `backups/` | Ignored database backups |
| `.driftpilot/` | Ignored scan reports, migration patch and older hand-off configuration |
| `Self-Maintaining-API-Drift/` | Separate ignored Git checkout used by the editable DriftPilot installation |
| `.venv/` | Local Python environment |

`PLAN.md` defines the build. `PROGRESS.md` records evidence and outstanding
work. `AGENTS.md` contains agent instructions. `README.md` provides setup
and usage instructions.

The local `.env`, `.env.tabletonight` and `licensegate.db` stay at the root
because existing startup commands read those paths. Local CA material stays
under `deploy/ca/`. Never publish these files.

Keep `frontend/dist/` available while serving the console. Keep the separate
DriftPilot checkout at its current location because its editable installation
references that path. Dependencies, active data, backups and source documents
are retained.

Python bytecode and tool caches can be regenerated. They are excluded from
Git. The superseded project plan is stored under `docs/archive/local/`.
