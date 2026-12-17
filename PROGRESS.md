# PROGRESS.md: build tracker for LicenseGate

**Read order for a new agent:** [AGENTS.md](AGENTS.md) (rules) → [PLAN.md](PLAN.md) (what to build) → this file (where we are). Update this file at the end of every work session: phase status, evidence, decisions, gaps, and the next concrete step.

## Phase status

| Phase | Status | Evidence |
| :--- | :--- | :--- |
| 1. Egress proxy and encrypted key vault | **Done (with noted gaps)** | 61 passed, 1 skipped (`pytest -q`, 2026-12-18); ruff and mypy clean |
| 2. License-as-Code compiler and review | Not started | |
| 3. Active enforcement and smart routing | Not started | |
| 4. Scanner, reconciliation, forecasting | Not started | |
| 5. Console | Not started | |
| 6. Reference application (TableTonight NYC) | Not started | |
| 7. Developer-time experience | Not started | |

## Environment facts (this machine)
- Windows 11, Python 3.11.9, Node 24. **Docker is not installed**, so PostgreSQL and Redis are not available here. Internet access works.
- Virtualenv: `.venv` at the repo root. Install: `python -m venv .venv` then `.venv/Scripts/python -m pip install -e ".[dev]"` (or the package list in `pyproject.toml`).
- Git: repo initialized on `main`, remote `origin` = `https://github.com/lohith889/LicenseGate.git`.

## How to run
```powershell
# tests
.venv\Scripts\python -m pytest -q -m "not network"   # unit tests, no internet
.venv\Scripts\python -m pytest -q -m network -rs     # real vendors and badssl.com hosts
.venv\Scripts\python -m ruff check backend scripts tests
.venv\Scripts\python -m mypy

# local gate over TLS
.venv\Scripts\python scripts\gen_env.py              # writes .env with fresh secrets (gitignored)
.venv\Scripts\python scripts\make_local_ca.py        # writes deploy\ca\ (gitignored); trust root-ca.pem
.venv\Scripts\python scripts\run_gate.py --cert deploy\ca\gate.lg.localhost.pem --key deploy\ca\gate.lg.localhost-key.pem
```
Admin calls use `Authorization: Bearer <LG_ADMIN_TOKEN>`; services call `https://gate.lg.localhost:8443/proxy/{vendor}/{path}` with `X-LG-Key`.

## Phase 1 record

### What was built
| Item (PLAN.md Phase 1) | Where | Notes |
| :--- | :--- | :--- |
| Virtual keys `lg_{env}_{service}_{32 random}`, HMAC-hashed, shown once | `backend/app/security/vault.py`, `api/admin.py` | Revoke and expiry enforced by the proxy |
| Fernet-encrypted vendor keys, master key from environment | `security/vault.py`, `config.py` | Wrong master key raises `VaultError` |
| `ANY /proxy/{vendor}/{path}` | `proxy/router.py` | Header/bearer/query key injection; client `X-LG-Key`, `Authorization`, cookies never forwarded; response headers allow-listed (rate-limit, `Deprecation`, `Sunset` kept); path-escape guard; body size limits; no redirects followed |
| Async usage events, attributed | `proxy/router.py` (`BackgroundTask`) | Stores path only, never the query (query may carry vendor keys) |
| Hash-chained audit and usage | `audit/chain.py` | `GET /api/audit/verify`; tamper and deletion detected in tests |
| Single outbound client factory | `security/http_client.py` | Verify always on, TLS ≥ 1.2/1.3 from policy, optional CA bundle, `trust_env=False` |
| Certificate pinning | `security/http_client.py` | Leaf SHA-256 checked **inside the TLS handshake** via a wrapped httpcore network backend, before any request byte is sent |
| Runtime TLS findings | `compliance_findings` | `TLS_VERIFICATION_FAILED`, `TLS_PIN_MISMATCH` (deduplicated while open) |
| Redaction | `security/redaction.py` | Log record factory + handler filter; virtual-key pattern + registry of decrypted/submitted vendor keys |
| TLS listener with local CA | `scripts/make_local_ca.py`, `scripts/run_gate.py` | Plain HTTP refused unless `LG_DEV_MODE=true` and loopback |
| Registration rules | `registry.py` | `LG-E105` (non-HTTPS, credentials/query in URL), `LG-E106` (TLS < 1.2), `LG-E108` (auth config) |

### Acceptance evidence (2026-12-18)
- Real vendor through the proxy: Open-Meteo forecast returned 200 with `current.temperature_2m`; usage row attributed to `planning/planner-service`; usage chain verified (`tests/integration/test_vendor_tls.py::test_real_vendor_through_proxy`).
- Fail closed on real bad certificates: `expired.badssl.com`, `self-signed.badssl.com`, `wrong.host.badssl.com`, `untrusted-root.badssl.com` → 502 `LG_UPSTREAM_TLS_ERROR` + finding; control `badssl.com` → 200.
- Pinning on a real host: correct leaf pin for `api.open-meteo.com` → 200; wrong pin → 502 `LG_UPSTREAM_PIN_MISMATCH` + finding.
- `http://` vendor registration rejected with `LG-E105` (unit and API tests).
- No raw secrets: test sends the virtual key and vendor key in path, query and a log line, then checks API responses, every DB table and captured logs (`test_no_raw_secret_anywhere`).
- Gate served over TLS by uvicorn with a generated local CA: trusted with the CA, rejected without it, plain HTTP not served (`tests/unit/test_listener.py`).

### Not verified / gaps (carry forward)
1. **Keyed real vendor** (Geoapify) not exercised: no key on this machine. Run with `LG_TEST_GEOAPIFY_KEY=<key> pytest -m network` once the team provides one. The keyless path and all injection styles are covered.
2. **PostgreSQL and Redis** not used: no Docker. Code uses SQLAlchemy and runs on SQLite; needs a run against PostgreSQL (add `psycopg`, set `LG_DATABASE_URL`). Virtual-key lookup currently hits the database on every request; Redis caching comes with Phase 3 meters.
3. **Hash-chain appends** are serialized with a process lock: correct for one worker. Multiple workers on PostgreSQL need a DB lock (for example `pg_advisory_xact_lock`) before scaling out.
4. **Schema migrations:** tables are created with `create_all`; add Alembic before the PostgreSQL stack.
5. **mTLS client certificates** for services are not enforced yet (the CA script can issue client certs with `make_leaf(..., client=True)`); planned with Phase 6 service wiring.
6. **Response bodies** are buffered (with a size cap), not streamed to the client.
7. Admin API uses one bearer token; users and roles arrive in Phase 5.
8. Starlette prints a deprecation warning recommending `httpx2` for TestClient; harmless for now.

### Decisions made (team may redirect)
- New validator code **`LG-E108`** for invalid vendor auth configuration (added to PLAN.md 4.2).
- Pins are SHA-256 of the **leaf** certificate (DER), lowercase hex; intermediate pinning not supported yet.
- Response bodies are decoded before return and `content-encoding` is not forwarded.
- Failed authentication attempts are also written to `usage_events` (outcome = error code) for audit.

## Next step (Phase 2)
Start `backend/app/compiler/`: Pydantic `LicensePolicy` schema exactly as PLAN.md 4.1, then `validator.py` with every code in 4.2 and a table-driven test per code. Only after the schema and validator pass, add the extractor (Groq, offline) and the review workflow. A Groq API key is needed for the extractor's real tests; ask the team for it.

## Session log
| Date | Agent work | Result |
| :--- | :--- | :--- |
| 2026-12-17 | Plan consolidated into PLAN.md, AGENTS.md written, git initialized | Docs only |
| 2026-12-18 | Phase 1 built and tested | 61 passed, 1 skipped (Geoapify, no key) |
