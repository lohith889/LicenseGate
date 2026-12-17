# PROGRESS.md: build tracker for LicenseGate

**Read order for a new agent:** [AGENTS.md](AGENTS.md) (rules) → [PLAN.md](PLAN.md) (what to build) → this file (where we are). Update this file at the end of every work session: phase status, evidence, decisions, gaps, and the next concrete step.

## Phase status

| Phase | Status | Evidence |
| :--- | :--- | :--- |
| 1. Egress proxy and encrypted key vault | **Done (with noted gaps)** | 61 passed, 1 skipped (`pytest -q`, 2026-12-18); ruff and mypy clean |
| 2. License-as-Code compiler and review | **Done (with noted gaps)** | 183 passed + 5 real-LLM tests passed (2026-12-18); ruff and mypy clean |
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
.venv\Scripts\python -m pytest -q -m llm -rs         # real Groq + real vendor pages (3 requests of the 100/day budget)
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

## Phase 2 record

### What was built
| Item (PLAN.md Phase 2) | Where | Notes |
| :--- | :--- | :--- |
| Policy schema (4.1) | `backend/app/compiler/schema.py` | Strict (`extra=forbid`); `when` grammar `metric op number`; `daily_quota` added next to `monthly_quota` |
| Validator, all codes in 4.2 | `compiler/validator.py` | `LG-E100`-`E113`, `W201`-`W204`; pure function; one table test per code; the 4 YAML examples in PLAN.md are parsed and validated by a test (spec = code) |
| Archetypes and starter rules | `compiler/templates.py` | `hard_quota`, `burst_billed`, `pay_as_you_go`, `flat_fee_seats`; `default_on_limit()` implements PLAN 3.6 defaults |
| Safe contract fetch | `compiler/fetch.py` | HTTPS only; public addresses only, checked at DNS time **and** at connect time (rebinding-safe); redirect re-checks; size/time limits; HTML to text; charset-safe decoding |
| LLM extractor (offline) | `compiler/extractor.py` | Groq `openai/gpt-oss-120b`, JSON mode, one request per contract; every quote must exist in the source or confidence is 0; values type-checked and bounded; missing fields fall back to safe defaults |
| Review workflow | `compiler/review.py`, `api/licenses.py`, tables `licenses`, `policy_reviews` | States draft / in_review / changes_requested / approved / active / rejected / superseded; approve, edit, reject, request changes, re-extract, activate, observe/enforce mode, diff against active; four-eyes via `LG_FOUR_EYES` |
| Active-policy lookup | `compiler/policy_store.py`, `LGState.policies` | Only `active` rows load; drafts and rejected never do |

### Acceptance evidence (2026-12-18)
- `tests/integration/test_phase2_real_documents.py` (markers `network`, `llm`; 3 Groq requests per run): real pages for **Resend**, **Ticketmaster** and **Calendarific** were fetched and extracted by the real model. Values matched the pages (Resend 100/day and 3,000/month with 429 refusal; Ticketmaster 5,000/day and 5/s; Calendarific 500/month); all quotes verified in the source; the three policies differ (on_limit `defer` / `degrade` / `require_approval`); each went through submit → blocked approval → edit → confirm → approve → activate, and active policies loaded in memory; audit chain verified.
- Review gating tests: approval blocked by validator errors, unconfirmed safety-critical fields and unacknowledged warnings; four-eyes; reject needs a reason and never activates; approved versions are immutable and tampering after approval is caught at activation (`LG_TAMPERED`).
- OpenRouteService's plans page is JavaScript-rendered and yields no text; compile fails with a clear error and the reviewer must paste the text (tested).

### Not verified / gaps (carry forward)
1. **Real Groq limits on this key** (read from response headers on 2026-12-18): `openai/gpt-oss-120b` allows **100 requests/day and 8,000 tokens/minute**. Hence one request per contract and a 12,000-character excerpt. Re-check on the Groq console; do not run the LLM tests in a loop.
2. **Derived values:** the model sometimes derives a number (for example Ticketmaster 5/s became `requests_per_minute: 300`). The quote is real but the arithmetic is the model's; reviewers should treat such values as proposals.
3. **PDFs:** the text layer is parsed (`compiler/pdf.py`, pypdf; page markers give page-aware citations). Scanned PDFs are refused (`LG_PDF_NO_TEXT`, no OCR by decision). Limits: 15 MB, 80 pages, 30 s. JavaScript-rendered web pages still return no text; paste the text or use a PDF.
4. **Roles are not enforced:** the actor comes from the `X-LG-Actor` header behind one admin token. Four-eyes compares actor strings, so it is a process control until Phase 5 adds real users.
5. **Edits create no new version** while a draft is in review (PLAN 3.5 says edits make new versions): edits change the draft in place with a full record in `policy_reviews`; once approved, versions are immutable and changes need a new draft (re-extract). Decision below.
6. **In-process policy lookup only:** Redis pub/sub hot-reload comes with Phase 3; `policies` is rebuilt on activation and on startup. No Docker here, so PostgreSQL and Redis remain untested.
7. **Allowed environments** are assumed `["prod"]` and flagged, because contracts rarely state them.
8. Policy `guards` only validate shape (`pii_filter`); their enforcement is Phase 3.
9. Groq key is read from `LG_GROQ_API_KEY` in `.env`; Keyed-vendor Geoapify test is still skipped (no key).

### Decisions made (team may redirect)
- Safety-critical fields (`max_cache_ttl_seconds`, `allow_ai_forwarding`, `pii_allowed`, `allowed_environments`, `hard_cap`) **always need human confirmation**, even when cited with high confidence, because injected text in a document can make a model emit a confident wrong value.
- Unstated optional values (burst limit, budget, per-minute limit) stay unset and are not flagged; the validator warns (`LG-W204`) if a request meter has no quota.
- New codes: `LG-E100` schema, `E110` rule params, `E111` trigger without a matching limit, `E112` no environments, `E113` overage without cap, `W204` no quota (all in PLAN.md 4.2).
- Critical + hard-capped vendors default to `defer`; standard + hard cap to `degrade`; optional + hard cap to `block`; no hard cap to `allow_overage` (critical) or `require_approval`.

### Findings from repeated real-LLM runs (Groq requests used so far today: about 15 of 100)
- The model sometimes joins two real sentences with `...` in one quote, and sometimes paraphrases a table label (for example 'Requests/month') that is not on the page. The verifier now accepts quotes whose every fragment, split at `...`, is found in order, and still zeroes anything invented. Wording varies between runs, so the real-LLM test asserts the invariant (unverified values have confidence 0 and need human confirmation; the key quota facts are verified), not exact quotes.

### PDF and document intake (added after Phase 2 review)
- Entry points: `POST /api/licenses/compile-pdf` (raw PDF body), `source_url` pointing at a PDF, and `python scripts/compile_doc.py --slug S --base-url U --file vendor_docs/x.pdf` (or `--url`). Third-party documents go in the gitignored `vendor_docs/` folder; do not commit them.
- Tests: generated PDFs (text, multi-page citations, scanned, encrypted, corrupt, oversized, slow) and a real public PDF over TLS. 195 passed, 1 skipped in the non-LLM suite.
- Waiting on the team: policy PDFs for the nine vendors (Ticketmaster, Geoapify, Calendarific, OpenWeather, Open-Meteo, OpenRouteService, Frankfurter, Resend, Groq). Not blocking: Phase 3 does not need them. Once supplied, run `compile_doc.py` per vendor, review in the queue, and resolve the "unverified" flags in PLAN.md 6.2 (Ticketmaster and Geoapify caching terms, Open-Meteo limits, Groq limits).

## Next step (Phase 3)
Build enforcement in `backend/app/proxy/`: `meters.py` (request counters per daily/monthly window, sliding burst windows, spend/token ledger, internal allowances) and `policy_engine.py` as the pure `decide(request_ctx, meter_state, policy) -> Decision`, using `LGState.policies` (active policies only). Write the table-driven tests for the engine first (same load sweep for several vendor archetypes), then plug it into `proxy/router.py` between key resolution and forwarding, honoring `activation_mode` (`observe` logs the decision but does not enforce). Redis is optional behind an interface because Docker is not installed here; implement an in-memory store first and a Redis store second.

## Session log
| Date | Agent work | Result |
| :--- | :--- | :--- |
| 2026-12-17 | Plan consolidated into PLAN.md, AGENTS.md written, git initialized | Docs only |
| 2026-12-18 | Phase 1 built and tested | 61 passed, 1 skipped (Geoapify, no key) |
| 2026-12-18 | Phase 2 built; real Groq and real vendor pages used | 183 passed, 1 skipped; 5 real-LLM tests passed |
