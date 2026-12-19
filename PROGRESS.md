# PROGRESS.md: build tracker for LicenseGate

**Read order for a new agent:** [AGENTS.md](AGENTS.md) (rules) → [PLAN.md](PLAN.md) (what to build) → this file (where we are). Update this file at the end of every work session: phase status, evidence, decisions, gaps, and the next concrete step.

## Phase status

| Phase | Status | Evidence |
| :--- | :--- | :--- |
| 1. Egress proxy and encrypted key vault | **Done (with noted gaps)** | 61 passed, 1 skipped (`pytest -q`, 2026-12-18); ruff and mypy clean |
| 2. License-as-Code compiler and review | **Done (with noted gaps)** | 183 passed + 5 real-LLM tests passed (2026-12-18); ruff and mypy clean |
| 3. Active enforcement and smart routing | **Done (with noted gaps)** | 257 passed (not network, not llm) + 9 network passed, 1 skipped (2026-12-18); ruff and mypy clean; real Open-Meteo enforcement test; see Phase 3 record |
| 4. Scanner, reconciliation, forecasting | In progress | M4 local acceptance checks passed. M2 summary and M4 PR workflow need hosted verification |
| 5. Console | **Done (with noted gaps)** | 650 offline tests passed (includes a real-Chrome journey over TLS); ruff and mypy clean; measured feed delay 1.4 s; see Phase 5 record |
| 6. Reference application (TableTonight NYC) | **Done (with noted gaps)** | 701 offline tests passed; live plan, currency, Resend delivery, revoked-key rejection, mTLS, latency measured (gate p50 314 ms vs direct 286 ms, 20 requests). Gaps listed under "Phase 6 open items" below. |
| 7. Developer-time experience | In progress | Scenes 1 and 5 verified live. Scenes 2 to 4 demonstrated locally. Scene 6 migration and Scene 7 quota estimates verified locally. Hosted checks and fix PR pending. |

## Pending verification

- Live OpenWeather to Open-Meteo failover passed in an isolated gate at 50% of a two-request test budget. Both responses were HTTP 200 and each meter counted one call. See [weather evidence](docs/evidence/phase3_enforcement.md#phase-6-live-weather-follow-up). The deployed policy and mTLS path still need an enforcement run.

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
2. **PostgreSQL and Redis** not used: no Docker. Code uses SQLAlchemy and runs on SQLite; needs a run against PostgreSQL (add `psycopg`, set `LG_DATABASE_URL`). Virtual-key lookup still hits the database on every request. Phase 3 did not add Redis: meters, cache and deferral are in-process (see Phase 3 gaps).
3. **Hash-chain appends** are serialized with a process lock: correct for one worker. Multiple workers on PostgreSQL need a DB lock (for example `pg_advisory_xact_lock`) before scaling out.
4. **Schema migrations:** tables are created with `create_all`; add Alembic before the PostgreSQL stack.
5. **mTLS client certificates** for services are not enforced yet (the CA script can issue client certs with `make_leaf(..., client=True)`); planned with Phase 6 service wiring.
6. **Response bodies** are buffered (with a size cap), not streamed to the client.
7. Admin API uses one bearer token; users and roles arrive in Phase 5.
8. Starlette prints a deprecation warning recommending `httpx2` for TestClient; harmless for now.
9. **Compose stack not created.** PLAN.md Phase 1 lists a compose stack (FastAPI, PostgreSQL, Redis). No `docker-compose.yml` or `Dockerfile` exists in the repo. Blocked by Docker not being installed here.
10. **"A grep of logs finds no raw keys"** is covered by an in-process test (`test_no_raw_secret_anywhere`), not by grepping real log files from a running gate.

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
6. **In-process policy lookup only:** `policies` is rebuilt on activation and on startup. Redis pub/sub hot-reload was planned for Phase 3 and is **not built**. Because of this, the acceptance line "a rejected draft never reaches Redis" is untested. No Docker here, so PostgreSQL and Redis remain untested.
7. **Allowed environments** are assumed `["prod"]` and flagged, because contracts rarely state them.
8. Policy `guards` only validate shape (`pii_filter`). Phase 3 did not enforce them either (see Phase 3 gap 4).
9. Groq key is read from `LG_GROQ_API_KEY` in `.env`; Keyed-vendor Geoapify test is still skipped (no key).
10. **What-if replay is not built.** PLAN 3.5 lists replay of recent usage against a draft; no endpoint or engine path does this. The engine is pure, so it can be added later.
11. **PATCH endpoint is not built.** PLAN 4.5 lists `PATCH /api/licenses/{id}`; edits go through the existing edit path instead.
12. **Only 5 vendors compiled.** Resend, Ticketmaster, Calendarific (tests) and Geoapify (pricing and terms PDFs) are compiled. OpenWeather, HeiGIT (OpenRouteService), Open-Meteo, Frankfurter and Groq are not. The PLAN 6.2 "unverified" flags stay open for them.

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

## Phase 3 record (enforcement and smart routing)

### What was built
| Piece | Where | Notes |
| :--- | :--- | :--- |
| Meters | `proxy/meters.py` | In-memory `MeterStore` (thread-safe): daily and monthly counters with UTC reset, sliding minute and burst windows, month spend and token ledger, upstream 429 rate. Only requests sent to a vendor are counted; refusals and cache hits are not. A Redis store is not built (no Docker here) |
| Decision engine | `proxy/policy_engine.py` | Pure `decide(ctx, state, policy)`; no I/O, no clock, no model. Guards (environment, requests per minute, burst ceiling), rules, `on_limit` with time-boxed override and fallback chain, internal allowances, cache ttl capped by the contract and per-path overrides |
| Request handling | `proxy/core.py`, `proxy/router.py` | `execute()` decides, then serves from cache, defers, fails over, downgrades the model, or forwards. The route is thin. Vendors with no active policy pass through unless `LG_REQUIRE_POLICY=true` |
| Cache | `proxy/cache.py` | Key = team, vendor, method, path, query, body hash (hashed, so no query text is stored); GET 200 only; honors `Cache-Control: no-store/private`; bounded; tagged `X-LG-Cache: HIT; ttl=N` or `MISS` |
| Deferral | `proxy/deferred.py`, table `deferred_requests` | At 100% with `defer`, the request is queued (body sealed with the vault key) and answered 202; replayed through the same decision after the window resets; not sent if its key was revoked. Background loop (`LG_DEFERRED_POLL_SECONDS`, 30 s) and `POST /api/deferred/drain` |
| Failover | `proxy/adapters.py` | Needs a registered response adapter and an active target vendor; otherwise the primary serves and a `FAILOVER_UNAVAILABLE` finding is raised. No real adapters yet (OpenWeather and Open-Meteo arrive in Phase 6) |
| Operator controls | `compiler/review.py`, `api/licenses.py` | `POST /api/licenses/{id}/limit-behavior`, `POST` and `DELETE /api/licenses/{id}/override`; reason required, validator re-run, version hash recomputed, audited; applies to the next request |
| Admin views | `api/admin.py` | `GET /api/meters/{vendor}`, `GET /api/deferred`, `POST /api/deferred/drain` |

### Acceptance evidence (2026-12-18)
- Table-driven engine tests (`tests/unit/test_policy_engine.py`, 33 cases): the same load sweep gives vendor-specific outcomes (optional+block, critical+defer, critical+capped overage with fallback chain, standard+degrade, alert-only); cache starts at 80% and never exceeds the contract ttl; forbidden caching is never offered; shedding takes dev and batch before standard and critical; requests-per-minute enforced with `Retry-After`; throttle, failover and downgrade rules; override expiry; USD overage caps; allowances; decisions are deterministic and name the rule that fired.
- Through the real proxy route (`tests/unit/test_enforcement_proxy.py`, 18 cases, policies activated via the real submit, approve, activate endpoints): observe versus enforce; cache MISS then HIT with the hit not using quota; cache scoped per team; a caching rule that contradicts the contract cannot be approved (LG-E101); `no-store` respected; environment guard; rate ceiling; shedding by priority; `block` to `allow_overage` takes effect on the very next request and is audited; validator refuses an uncapped overage change; time-boxed override with permission limits; deferral with sealed body, replay only after the window resets, no replay after key revocation; failover through an adapter (150 requests, 150 succeeded, 50 served by the primary then 100 by the backup, meters 50 and 100); failover without an adapter refused and flagged; token meter prices usage and downgrades the model at 50% of budget; `LG_REQUIRE_POLICY`; usage events record the decision applied.
- **Real vendor, real enforcement** (`tests/integration/test_vendor_tls.py`, marker `network`): Open-Meteo with an internal allowance of 3 per day (real limit is far higher): three real 200 responses, the fourth refused by LicenseGate (`LICENSE_QUOTA_EXCEEDED`) without leaving the machine; meters and usage events agree.
- **Measured overhead** (`tests/unit/test_overhead.py`, run with `-s`; this machine, SQLite, in-process client, vendor double): decision step p50 0.24 to 0.48 ms, p95 0.4 to 1.1 ms over 5,000 calls. Whole route minus a `/healthz` baseline: added p50 **3.2 to 4.9 ms** across four runs (target 5 ms; runs vary with machine load, so the test guard is 8 ms, and CI uses `LG_LATENCY_BUDGET_MS=25`). The usage-event write (hash-chained SQLite commit) costs about 8 ms p50 but runs after the response is sent.
- Failover success in the scripted run: 150 of 150 requests succeeded (the 99.9% prod target is met for that run; it is a small run, not a load test).

### Defects found and fixed during the phase
- The failover rule parameter is `target_vendor` in PLAN.md and the validator, but the first engine version read `to`, so a validated failover would never have fired. Fixed, with tests.
- In PLAN.md `on_limit.override` is the permission for overrides, not the active override. The active override now lives in `on_limit.active_override`; the permission (`allowed`, `max_duration_minutes`) is enforced.

### Not verified / gaps (carry forward)
1. **Single process only.** Meters, cache and the deferred queue loop live in one worker. No Redis pub/sub hot-reload and no shared meters across workers; PostgreSQL and Redis remain untested (no Docker).
2. **Alerts are only recorded in the decision**, not delivered: no email or Slack channels exist until Phase 5. `alert` rules do not notify anyone yet.
3. **Throttle rates and allowances are per vendor, not per team or service.** A service-level allowance (PLAN 3.8) needs a per-key meter dimension.
4. **Guards** other than environment, requests per minute and the burst ceiling are not enforced: `pii_filter`, `allow_ai_forwarding` and the attribution header are validated as shape only. PLAN 3.2 step 3 still lists them.
5. **`defer` replays after the window resets** but the caller got a 202 and does not receive the vendor's eventual answer; only the status is stored.
6. **Usage events do not yet carry a cost or rule column**; the decision is encoded in the `outcome` text (48 characters). A schema change needs a migration; Alembic is not set up.
7. `downgrade_model` ignores the `shed_priorities` parameter shown in the PLAN example.
8. The `meter: credits` question for Geoapify is unresolved (see vendor PDF findings): credits map to `requests`.
9. The decision step reads no disk, but key and vendor lookups still read SQLite per request (about 1.2 ms). A key and vendor cache would remove that.
10. **`forecast_days_to_limit` always returns None**, so any rule on it never fires. Needs the Phase 4 forecaster.
11. **Vendor rate-limit and `Deprecation`/`Sunset` headers are passed through but not read into meters** (PLAN 3.2 step 7). Reconciliation with vendor counters is Phase 4.
12. **95% failover covered in automated tests.** The proxy test now checks both 50% and 95% with vendor doubles. Real weather adapter verification remains open.
13. **Latency target and guard differ.** The PLAN target is p50 under 5 ms. The test guard is 8 ms, and CI uses 25 ms. The measured value on this machine is 3.2 to 4.9 ms, so the target is met locally but is not guaranteed on other hardware.

### Decisions made (team may redirect)
- A vendor with no active approved policy passes through (Phase 1 behavior) unless `LG_REQUIRE_POLICY=true`. For production, set it to true.
- `observe` mode forwards everything, counts it, and stores `observed:<action>:<rule>` in the usage event.
- An uncapped-overage cap that cannot be measured (USD cap with no price per 1,000) lets the request through and adds an `overage_cap_unmeasurable` alert, rather than blocking a possibly critical vendor.
- Shed and threshold-throttle rules never apply to `critical` priority keys; an explicit `block` or `on_limit` mode still can.

## Phase 4 M1 initial slice (historical)

- Local discovery, Python AST call extraction, basic constant folding, trusted host map, scalar config references and HMAC matching are in backend/app/scanner. Added pathspec as a direct dependency. No repository code is imported.
- Offline pytest passed 417 tests with 16 network/LLM tests deselected. Ruff and mypy passed. tests/unit/test_scanner.py covers 150 parameterized HTTP cases across three clients, five methods and ten URL forms. Bypass precision 90/90 and recall 90/90 (100% each on this matrix), 45 clean negatives, 15 dynamic URLs reported unresolved. Eight additional config examples each found a generated key both linked and standalone. The Kubernetes case traces settings.MAPS_KEY across two files to the value line. One discovery test covers ignored files, syntax errors and non-execution.
- M1 remains open. The matrix repeats URL forms and does not establish performance on general repositories. Config parsing handles simple lines only. The settings resolver covers direct imports of module-level instances with class attributes. Scope shadowing, more complex flows, SDK clients, approved YAML catalogs, vault integration, full config parsing and labeled sample repositories remain. Use local trusted directories only until intake hardening.

## Phase 4 M1 completion

- The local Python scanner passed the M1 labeled gate. [Corpus evidence and limitations](docs/evidence/scanner_m1.md) covers 214 labeled cases, 146/146 bypass precision and recall, 15 unresolved dynamic URLs, and detection of all 51 generated credential placements. The sample repository linked a class method to the Kubernetes value through a settings module.
- Added scoped imports, client and SDK resolution, structured config handling, an internal IR, encrypted vault integration and digest-pinned Groq and Geoapify catalogs. The compiler proposes matching digests for explicit confirmation. No production policy was activated.
- Offline suite passed 478 tests including 219 scanner tests. 16 live network/LLM tests excluded. Ruff passed and mypy checked 42 source files. OpenWeather verification remains pending.

## Phase 4 M2 record (2026-12-18)

- Added bounded Python data flow and shared rules for cache TTL, AI forwarding, PII, secret logging and TLS. The active policy supplies invariant fields and endpoint limits. Uncertain settings and depth limits produce findings. See [M2 evidence](docs/evidence/scanner_m2.md) for supported patterns and limitations.
- Six M2 tests passed. The 52-file labeled corpus produced 12 cache, 5 AI forwarding, 6 PII, 5 logging and 8 TLS true positives. Each rule measured 100% precision and recall on these labels. The full offline run passed 484 tests with 16 network/LLM tests excluded. Ruff, mypy (44 files) and git diff --check passed.
- Added per-rule metrics to the tests workflow. Parsed the workflow and checked local extraction of all five rows. No push or hosted run was performed. OpenWeather remains pending.

## Phase 4 M3 record

- Added tree-sitter JS and TS frontends, scoped file-map imports and shared call and sink reporting. The updated Groq catalog needs a new review for policies pinned to the prior digest.
- Each language passed 214 labeled cases with 146/146 bypass precision and recall, 53 clean negatives and 15 unresolved dynamic calls. All 50 planted credential placements per language were found, including the separate literal test. Both languages passed the 52-file data-flow port. See [evidence](docs/evidence/scanner_m3.md).
- Offline suite passed 594 tests with 16 network/LLM tests deselected. Ruff and mypy passed (45 source files). OpenWeather and the hosted M2 summary remain pending.

## Phase 4 M4 delivery record

- Added lg scan with explicit host mode or a trusted read-only SQLite catalog, JSON baselines, SARIF 2.1.0 output and a new-high exit gate. Added optional pre-commit hook metadata and a CI fixture smoke check. See README for limitations of the location-based fingerprints and confidence-only severity mapping.
- Installed CLI detected one bypass at service.py line 7 in sample_bad_repo and exited 1. The offline suite passed 596 tests, 16 excluded. Ruff and mypy passed (47 files). Both YAML files parsed locally. Hosted CI, pre-commit execution and external SARIF validation remain unverified.

### M4 incremental delivery

- Added --diff-stdin with transitive importer selection and conservative full-scan fallbacks. Seven focused tests cover Python, JavaScript, TypeScript, deletion, config credentials, input validation, CLI gating and timing. Offline pytest passed 603 tests with 16 deselected. Ruff and mypy passed (48 files).
- [Synthetic timing](docs/evidence/scanner_m4.md) measured 7.452 seconds full and 2.230 seconds incremental over 100,000 Python lines. Both were within the stated local targets. The scanner still parses all discovered files. No remote CI run or real repository review was performed.

### M4 scan and triage API

- Added authenticated local scan, findings and triage routes. LG_SCAN_ROOTS defaults to an empty map. Scanner details extend compliance findings through a linked table. Scan and triage changes commit with hash-chained audit records. Suppression changes stored triage only. Reports remain complete.
- Offline pytest passed 605 tests with 16 network/LLM tests deselected. Ruff, mypy (49 files) and git diff --check passed. API tests cover access control, generated-key redaction, baseline state, incremental input, deduplication, suppression expiry, reopening and chain verification on isolated SQLite. No local repositories were enabled in the user's environment.

### M4 repository review and PR integration

- [Repository review](docs/evidence/scanner_m4.md) records pinned scans of HTTPcore, Groq Python and Open-Meteo Python. Eight real TLS settings were in tests. One commented JSON file remained unresolved. Dynamic niquests session calls were missed. Fixed three multiline TOML parsing warnings.
- Added a read-only PR workflow using the trusted base scanner, a fresh baseline, escaped annotations and an uploaded SARIF artifact. Local offline suite passed 607 tests with 16 excluded. Ruff, mypy (49 files), workflow YAML parsing and git diff --check passed. The current committed base lacks the CLI and annotation helper. The workflow fails closed until both are present on the base. No commit, push or hosted run was performed.

### M5 remediation and intake

- Added review-only Python proxy and positive TTL edits with source digest checks. The apply-and-rescan test cleared both target rules on a UTF-8 CRLF fixture. JSON and CLI handoff export suggested edits. No DriftPilot consumer or PR integration contract was found.
- Added bounded in-memory ZIP and pinned public GitHub intake for CLI and configured admin aliases. Live CLI scan of HTTPcore revision 10a658221deb38a4c5b16db55ab554b0bf731707 reported eight TLS findings, matching the local checkout. Added hostile path, symlink, size, URL, redirect and 50 seeded parser mutation cases. This is a smoke test, not a comprehensive parser security assessment.
- Offline pytest passed 625 tests, 16 excluded. The final handoff change was checked separately with 20 focused tests. Ruff and mypy passed (51 files). JS/TS remediation, unsupported Python cases, real DriftPilot handoff and hosted CI remain open.

### Phase 4 runtime analytics

- Added lifecycle and numeric rate-header inspection, contract-window reconciliation and authenticated GET /api/analytics/forecast/{vendor}. The engine now receives forecast_days_to_limit for supported request windows. This supersedes Phase 3 gaps 10 and 11 for the documented formats.
- [Runtime evidence](docs/evidence/runtime_analytics.md) records 10.0 projected days for a known ten-day workload, range 8.33–12.5, and four unexplained calls in a controlled proxy test. Default tolerance is 10% of proxy delta. Estimates and counters are single-process. No live account reconciliation was performed.
- Offline pytest passed 638 tests with 16 network/LLM tests deselected. Ruff passed and mypy checked 54 source files.

### Phase 4 certificates and API-BOM

- Captured verified peer expiry in the proxy, persisted last observations and added startup and hourly sweeps with audited LG-W202 transitions. Added authenticated GET /api/reports/api-bom with registered vendor metadata, policy summaries, attributed request counts, certificate status and open findings.
- Offline suite passed 640 tests with 16 excluded. One targeted real Open-Meteo TLS integration test passed separately. [Runtime evidence](docs/evidence/runtime_analytics.md) describes lifecycle, redaction and live capture. Observations may be stale without traffic. Simulated lifecycle tests exercised the thresholds without waiting for a real renewal.

## Phase 4 honeytokens and history

Implemented HMAC-only decoy registration, revocation, gateway alerts and audit records. Added reviewed database history scanning over bounded Git patch input with revision-aware reports. See README for usage and limits.

Offline pytest passed 642 tests with 16 network/LLM tests deselected and one Starlette deprecation warning. Ruff passed and mypy passed on 58 files. Generated fixtures covered repeated and revoked decoy use, redaction, historical matches and input limits. No live decoys or real repository credential scans. History coverage has no labeled precision or recall estimate yet.

## Phase 4 local acceptance review

The offline suite passed 643 tests with 16 network/LLM cases deselected and one Starlette warning. Ruff and mypy passed. The reviewed vault fixture in test_scanner_m1.py produced one linked checkout bypass at service.py line 7 with the definition at line 3 and no extra findings. The simulated ten-day forecast passed the tolerance and range checks in test_analytics.py. The [M4 review](docs/evidence/scanner_m4.md) already covers three repositories and both timing budgets.

History now rejects incomplete hunks and extra body lines. In test_history_corpus, 50 generated patches repeated three generated credentials across five prefixes, two revision lengths and mixed line endings. All 150 added placements matched revision, file, line, byte column and clause. Precision and recall were both 150/150. Removed keys, unchanged context and placeholders produced no extra findings. This measures the generated cases only. Git failure between complete hunks still requires checking pipeline status.

## Phase 5 record (console, first slice, 2026-12-18)

### What exists
- `backend/app/api/console.py`: `POST /api/console/login|logout`, `GET /api/console/overview` (role plus per-vendor forecasts), `GET /api/console/audit` (admin only). Roles come from `LG_VIEWER_TOKEN`, `LG_REVIEWER_TOKEN`, `LG_ADMIN_TOKEN`; a token matching more than one role is refused. Session cookie `__Host-lg-console` (Secure, HttpOnly, SameSite=Strict), 30-minute expiry, server-side in-memory sessions keyed by a SHA-256 of the cookie. All routes need HTTPS and header `X-LG-Console: 1`, and answer `Cache-Control: no-store`. Login and logout are audited.
- `frontend/` (React 19 + Vite): `main.jsx`, `style.css`, built to `frontend/dist` and served at `/console` when the folder exists (`dist` and `node_modules` are gitignored).
- `tests/unit/test_console.py`: one flow test (401 without a session, 403 without HTTPS/header, viewer login, viewer refused on audit, logout ends the session, admin sees the audit check).

### Verified (this session)
- Offline pytest passed (`-m "not network and not llm"`), ruff passed, mypy passed on 59 files. `npm --prefix frontend run build` succeeded (23 modules, 195.7 kB JS). I did not open the console in a browser, so the UI itself is unchecked.

### Slice 2: live feed, key list, revoke (2026-12-18)
- `GET /api/console/feed?after=<id>` (viewer and up) returns usage events newer than `after` with vendor slug and key prefix; the UI polls every 2 s. `GET /api/console/keys` (reviewer and up). `POST /api/console/keys/{id}/revoke` (admin only, audited as `console.key.revoke`). Role ranks are enforced by the API (`at_least`).
- `test_feed_keys_and_revoke`: feed rows equal the `usage_events` rows returned by `/api/usage` (request id, service, status, outcome); viewer gets 403 on keys and revoke, reviewer gets keys but 403 on revoke, admin revokes and the key's next proxy call returns `LG_KEY_REVOKED`, which then shows in the feed; the raw key and `key_hash` never appear in feed or keys responses.
- Offline pytest 645 passed (16 deselected), ruff and mypy clean, frontend builds. Still not opened in a browser.
- Deviation: the feed is polling (2 s), not SSE/WebSocket; latency to appear is up to about 2 s plus request time, not measured. The feed has no cost, cache hit/miss or rule columns (usage events do not store them; the decision is in `outcome`). Issue/rotate keys is not in the console yet.

### Slice 3: review, operator controls, keys, findings, sessions (2026-12-18)
- `backend/app/api/console_ops.py`: console routes that call the same functions as the admin API, with the console role check in front. Viewer: feed, overview, meters, findings list, active policies, deferred queue. Reviewer: policy queue and review panel (validator issues, citations and confidence, diff against active, history), edit, confirm, submit, approve, reject, request changes, findings triage, API-BOM (includes certificate status). Admin: activate, observe/enforce switch, limit behavior, time-boxed override, issue, rotate and revoke keys, audit-chain check.
- Actor identity: the sign-in form takes an optional name; audit entries now carry `role:name` (for example `reviewer:alice`) for review, limit-behavior, key and triage changes. Four-eyes therefore compares `role:name` strings. The name is self-declared (one shared token per role), so it is a process control, not authentication of a person.
- Sessions: login is locked for 5 minutes after 5 failures from one address (429); 30-minute expiry is tested with a fake clock (valid at 1,799 s, refused at 1,801 s).
- Tests (`tests/unit/test_console.py`, 5 tests): reviewer approves but gets 403 on activate and limit behavior; admin activates, the policy blocks at its quota (403 `LICENSE_QUOTA_EXCEEDED`), the admin switches to `allow_overage` and the next request passes; meters match; audit actors recorded; viewer and reviewer 403 on admin routes; key issue and rotate (old key then fails with `LG_KEY_REVOKED`); no raw key in listings; expiry and lockout.
- A newly issued or rotated virtual key is returned once in the response and shown once in the UI. This is a deliberate exception to "no raw key anywhere in the console"; vendor keys are never returned.
- Offline pytest 648 passed (16 deselected), ruff clean, mypy clean (60 files), `npm run build` succeeds. **The UI has not been opened in a browser**: the console requires HTTPS and I did not run the TLS gate plus a browser session here, so layout and click paths are unchecked.

### Slice 4: gap closure (2026-12-18)
- **Real browser test:** `tests/browser/test_console_browser.py` starts the gate over TLS (throwaway local CA, database and secrets) and drives Google Chrome through Playwright. Viewer sees Traffic but no Keys tab; the feed shows 12 seeded requests; reviewer runs the replay (would refuse 8 of 13), submits and approves, and has no activate button; admin activates in enforce mode, applies a limit-behavior change, issues and rotates a key (shown once), and verifies the audit chains; no page errors. Skipped when Playwright, Chrome or `frontend/dist` is missing (CI has no Chrome, so it skips there). Only the browser accepts the throwaway certificate.
- **What-if replay:** `GET /api/licenses/{id}/what-if` and the console route replay recorded requests (default 24 h, up to 20,000) through a draft with the pure engine and a private meter store. Not simulated: cache hits, failover, model downgrade, upstream 429 history (listed in the response and the UI). Tested: 12 recorded requests against a draft quota of 5 gives 5 allowed, 7 refused, the live meter untouched.
- **Limit Behavior impact:** `GET /api/console/impact/{vendor}` returns served versus refused counts over a window and this month's metered spend; shown on the panel.
- **Reconciliation panel:** vendor-reported counters (limit, remaining, delta) beside proxy counts and the gap. It stays empty until a vendor sends rate-limit headers.
- **Sessions persist** in table `console_sessions` (SHA-256 of the cookie only), so a restart no longer signs everyone out. Login lockout stays in memory.
- **Feed:** polling interval is now 1 s. Measured in Chrome from sending a request to the row being visible: 1.39 s in three runs (includes the request itself). Still polling, not SSE.

### Not built / remaining Phase 5 gaps
1. **Feed is polling**, not SSE/WebSocket; no cost, cache hit/miss or rule columns (usage events do not store them; needs a schema change and migration).
2. Reviewer and admin share one token per role; the sign-in name is self-declared. No individual accounts or SSO.
3. No compile or re-extract UI and no vendor registration UI (admin API and `scripts/compile_doc.py` only).
4. No alert delivery (email or Slack); `alert` actions are only recorded.
5. Lockout is per client address and in memory; behind a proxy all users would share one address.
6. Reconciliation has only been exercised with unit-level counters, not a live vendor account.

## Phase 6 record (started 2026-12-18)

### Built
- **mTLS service identity.** `scripts/run_gate.py --client-ca <root-ca.pem>` makes the listener verify client certificates during the TLS handshake (optional, so the browser console still works). With `LG_MTLS_REQUIRED=true` the proxy route needs a verified certificate whose common name equals the virtual key's service: none gives 401 `LG_MTLS_REQUIRED`, a valid certificate of another service gives 403 `LG_MTLS_IDENTITY_MISMATCH`, and a certificate from a different CA is refused at the handshake. A revoked key is still refused with the right certificate. uvicorn does not pass peer certificates to the app, so `backend/app/security/mtls.py` records the verified certificate per connection (keyed by peer address) and forgets it when the connection closes. `scripts/make_local_ca.py --client NAME` issues service certificates.
- **Tests** (`tests/unit/test_mtls.py`, 3 tests, a real TLS listener with a throwaway CA): the three cases above, keep-alive reuse, cleanup on close.
- **CI check for test doubles** (`scripts/check_no_doubles.py`, step in `tests.yml`, 3 tests): fails when `deploy/`, `apps/`, compose files, Dockerfiles or Caddyfiles mention `tests/doubles`, `EchoVendor`, mock vendors or traffic simulators. It currently checks 0 files because no deploy config exists yet, so it proves only the matching rules.
- Offline pytest 656 passed (16 deselected), ruff and mypy clean (62 files).

### Not done (Phase 6)
1. **Needs facts only the team has:** real keys for Ticketmaster, Geoapify, OpenWeather (the current one returns 401), HeiGIT/OpenRouteService, Resend and Groq; the Phase 6 vendor policies still need compile, review and approval (only Ticketmaster and Geoapify PDFs were compared); hosting and whether to run Caddy natively on this machine (Docker is not installed).
2. mTLS is exercised with a test listener only. The mTLS client path is not used by any real service yet, and certificate revocation is by key revocation (no CRL or OCSP).
3. The TableTonight application and its services, real weather adapters (OpenWeather, Open-Meteo), internal allowances, the planted legacy script, Playwright journeys of the app, backups, metrics and alerts, the runbook: not started.
4. Phase 3 and 5 gaps that belong to this phase remain (per-service allowances, alert delivery, PostgreSQL and Redis).

### Phase 6 update: credentials and weather failover (2026-12-18)
- **Keys now available** (names only; values are in the gitignored `.env`): `LG_GROQ_API_KEY`, `LG_TEST_GEOAPIFY_KEY`, `LG_TEST_OPENWEATHER_KEY` (new), `RESEND_API_KEY`. **Not available yet:** Ticketmaster and OpenRouteService (HeiGIT) keys. Open-Meteo and Frankfurter need none.
- **Live checks run:** the OpenWeather credential now works (live OpenWeather call and live failover to Open-Meteo both returned 200, `test_live_weather_failover` passes). The keyed Geoapify test through the proxy passes (it was skipped before because `tests/conftest.py` did not read `.env`; it now loads `LG_TEST_*` names from `.env`, real environment variables still win). Resend has not been called yet (no free read-only check was run; the first real send will be through the proxy with a `defer` policy).
- **Real OpenWeather to Open-Meteo adapter** (`backend/app/proxy/weather_adapters.py`, registered at startup): maps `main.temp`, `main.humidity`, `wind.speed` (m/s) and `coord` from Open-Meteo's answer; other OpenWeather fields (weather description, pressure, clouds, sun times) are not mapped and callers must treat them as optional. Metric `data/2.5/weather` only. Proxy hardening: a request with no equivalent at the backup is served by the primary with finding `FAILOVER_UNSUPPORTED_REQUEST` (the meter has already counted it against the backup in that case, a small known miscount); a backup answer that does not match the expected shape returns 502 `LG_FAILOVER_RESPONSE` with finding `FAILOVER_RESPONSE_UNMAPPED` instead of a crash.
- Tests: 7 new unit tests (mapping, refusals, both failure paths) plus the live test. Offline suite and checks pass.
- **Known flaky external test:** `test_bad_certificates_fail_closed` returned 504 (vendor timeout after 15 s) for some `badssl.com` hosts in two runs while `badssl.com` itself answered in 2.7 s. The request still fails closed; the test expects 502 and needs a longer timeout or a retry. Not investigated further.

### Phase 6 update: TableTonight skeleton (2026-12-18)
- **Built** (`apps/tabletonight/`): a FastAPI app whose only outbound path is `GateClient` (HTTPS only, certificates verified, optional local CA bundle and mTLS client certificate, virtual keys only; no vendor key anywhere in the app). Endpoints: `GET /api/plan` (Geoapify geocode and restaurants, OpenWeather current weather, Ticketmaster events), `GET /api/currency` (Frankfurter), `POST /api/reserve` (Resend confirmation email), `POST /api/concierge` (Groq; emails and phone numbers are removed before the text leaves the app). Each section fails alone and reports `ok`, `error` with the gate's code, `not_configured` or `skipped`; nothing is fabricated when a vendor is missing. Attribution strings are returned (Geoapify; Open-Meteo CC BY when the weather came from the failover). Run with `python -m apps.tabletonight.main` (TT_* variables are listed in that file).
- **Decision on the missing Ticketmaster and OpenRouteService keys:** AGENTS.md rule 5 forbids mock vendors outside tests, so I did **not** add a mock to the app. Events and travel time report `not_configured` until `TT_KEY_EVENTS` and `TT_KEY_ROUTE` exist (and the vendors are registered and have approved policies). The test suite uses test-only shape fixtures for them. The travel-time call itself (OpenRouteService) is not written yet.
- **Tests:** 5 unit tests through a real gate in the test process with a test-only vendor router (virtual key only, vendor key injected by the gate and never seen by the app; missing key reported; one vendor failing does not hide the rest; email sent and personal data stripped; https-only). 1 live test (`tests/integration/test_tabletonight_live.py`, marker `network`) ran the plan against **real** Geoapify, OpenWeather and Frankfurter through the gate: location, 10 restaurants, current temperature and a EUR rate came back; Ticketmaster and route reported `not_configured`; no key in the output. Offline suite 668 passed (17 deselected), ruff clean, mypy clean (68 files, now including `apps`).
- **Real-data finding:** geocoding the text "New York" returns New York State (43.16, -75.84) and zero restaurants within 3 km. "New York City" returns Manhattan (40.71, -74.01). The default city is now "New York City".
- **Not done:** Resend and Groq were not called live (Resend needs a recipient the account may mail; Groq uses the daily budget). The reservation deposit (Stripe) was dropped from the plan, so reservations are stored in memory only. No front-end for the app, no separate services (one process uses four virtual keys, so per-service attribution is by key, not by process), no policies compiled or approved for the vendors yet (calls pass through because `LG_REQUIRE_POLICY` is not set in tests; the repo `.env` sets it, so a gate started from `.env` will refuse vendors without an active policy), no seed script that registers vendors and issues keys on the real gate.

### Phase 6 update: policies, seed script, real gate running (2026-12-18)
- **Documents checked:** [vendor_pdf_completeness.md](docs/evidence/vendor_pdf_completeness.md) lists what each supplied file contains and lacks. Main gaps: OpenWeather's free-plan limits are not in its file; Open-Meteo's free tier is non-commercial (no schema field) and has an hourly limit (no field); HeiGIT's terms contain no numbers; Groq's page yielded no usable limits.
- **Drafts compiled** into the real database (using the Groq key, 5 requests): #5 openweather, #6 open-meteo, #7 geoapify v4, #8 resend (critical), #9 groq. All wait for human review; none is active. Groq (#9) and the OpenWeather `hard_cap` need a reviewer decision before approval.
- **`scripts/seed_tabletonight.py`:** registers the six vendors (geoapify, openweather, open-meteo, frankfurter, resend, groq) on a running gate over verified TLS using keys from `.env`, issues four virtual keys (search, planner, notify, concierge) and writes them once to the gitignored `.env.tabletonight`. Re-running skips what exists. Ticketmaster and OpenRouteService are not registered (no keys).
- **Running now (local, started from this session):** gate on `https://localhost:8443` (local CA in `deploy/ca/`, gitignored; use `localhost`, because Python on this machine cannot resolve `*.localhost` names) and TableTonight on `http://127.0.0.1:8000`. With `LG_REQUIRE_POLICY` set, every vendor call is refused with `LG_NO_POLICY` until its policy is approved and activated: verified through `/api/plan` and `/api/currency`. This is the intended behavior, not a defect.
- **To finish:** open `https://localhost:8443/console/`, sign in with the admin token, review each draft in Policies (confirm or edit the flagged fields, approve, activate in observe mode first), then call `/api/plan`.
- **Review status (checked in the database and audit log, 2026-12-18 07:25 UTC):** the reviewer (`admin:sample`) confirmed the flagged fields and **approved** #5 openweather, #6 open-meteo, #7 geoapify v4, #8 resend and #9 groq. **None is activated yet** (`activation_mode` empty, `/api/licenses/active` empty), so the gate still answers every vendor call with `LG_NO_POLICY`; TableTonight `/api/plan` and `/api/currency` show that. Remaining step: activate each in observe mode from the console (Policies, Activate in observe mode), run the plan, then switch to enforce.
- **Blocks and findings this session:** (1) Python on this machine cannot resolve `*.localhost`, so TableTonight and the seed script use `https://localhost:8443`; `curl` on Windows (schannel) cannot check revocation for the local CA, Python can. (2) Groq's draft values are measured, not documented (see the completeness note). (3) Reservation email recipient confirmed by the user (the earlier address was a typo); it is kept out of the repository and no email has been sent because the Resend policy is not active.
- **Activated in observe mode (2026-12-18):** openweather, open-meteo, geoapify v4, resend and groq (the first two were done in the console; the rest through the admin API, audited as `console-admin`). A **Ticketmaster policy (v1) was already active** from the earlier Phase 2 work; it was not reviewed in this session.
- **Live results through the gate:** `/api/plan` for New York City returned the location (New York City, OpenStreetMap), 10 restaurants from Geoapify and current weather from OpenWeather (served by the primary, no failover). Events and travel time report `not_configured`. `/api/currency` returns `LG_NO_POLICY` because **no Frankfurter policy was compiled**.
- **Resend live:** one test reservation email was sent through the gate to the confirmed test address (Resend returned an id; the email itself was not checked in an inbox).
- Not done: Frankfurter policy; Ticketmaster and OpenRouteService keys; move to enforce.

## Next step (current)

Scene 1 confirmed at 4149771. Scene 2 demonstrated locally using the installed CLI.

**Phase 7, scenes 3 and 4** - After publication, verify SARIF annotations, artifact upload and the required scan check on a hosted failing and fixed PR. Verify the Policy review job summary on a policy PR once the trusted base includes the helper. Live rollout needs a reviewed proposal and human approval. Scene 5 verified live. Scene 6 local migration verified. The fix PR is pending. Scene 7 estimates verified locally. After publication verify the quota comment and update on a same-repository PR.

**Open items, deferred by the user (see "Phase 6 open items" below):** live Resend deferral; alert delivery; reconciliation with the Geoapify dashboard figure; Tickets.dev and Groq limit confirmations.

Everything in the log below this heading is historical. Current status is in the phase table at the top of this file.

## Phase log (historical, Phase 6 and earlier)

Console follow-up: reproduced HTTP 422 on the optional name with an internal space. Rebuilt the console to trim surrounding whitespace, explain the allowed characters and preserve the token during local name correction. Seven console and browser tests passed, including correction in Chrome. The full suite was not rerun for this UI change.

Console diagnostic on the running HTTPS gate at localhost port 8443 returned 200 for sign-in with the configured admin token, overview and sign-out. Only the admin role had a token configured. The served bundle matched the local build. The older sign-in message was not reproduced. Browser state at the time of the error is unknown.

Frankfurter policy #10 v1 is active in observe mode after human approval. The live TableTonight request to `/api/currency?to=EUR` returned USD to EUR 0.93362 dated 2026-12-17. Usage event 19 recorded planner-service, planning, prod, /v1/latest, HTTP 200, forwarded.

FreeRoute replaces OpenRouteService for walking times. Draft #11 used the supplied PDF. Check the account tier before confirming limits. The PDF lists 1,000 free and 10,000 authenticated requests per day, while the public site advertises 5,000 free. The draft selected 1,000. Matrix shape and units need live verification.

Tickets.dev replaces Ticketmaster for events. Draft #12 used a manual summary of [official discovery documentation](https://tickets.dev/docs) saved locally in vendor_docs/tickets-dev-events.txt. Review LG-W204, quotas and data rights. City search is free text and may include other matches. No capture endpoint is used.

FreeRoute #11 was active. Activated human-approved Tickets.dev #12 in observe mode. One isolated request per provider returned HTTP 200 through the HTTPS gate. Usage recorded planner-service/planning/prod for FreeRoute and search-service/discovery/prod for Tickets.dev. One additional /api/plan request on port 8001 returned ten restaurants, ten positive walking times, ten events and successful weather. Kept the older process on 8000 to preserve in-memory reservations. Each instance has separate reservation state. Deployed enforcement and mTLS checks remain pending.

Calendarific national holiday lookup and optional search-service registration are implemented. See [setup](README.md#optional-holidays). The compiler pipeline exited 1 but the database confirmed draft #13 with 500 monthly requests and no validator issues. Human confirmation is pending for hard cap, AI forwarding, environments, cache TTL and PII. Offline tests passed 674 with 17 deselected and five warnings. Ruff and mypy passed. The running app predates this change.

Calendarific #13 was active in observe mode. Registered the vendor and issued TT_KEY_HOLIDAYS for search-service. Started the updated app on port 8002 to preserve prior in-memory reservations. One live NYC plan for 2026-12-25 returned Christmas Day as a national holiday with Calendarific attribution. Usage event 37 recorded search-service/discovery/prod, HTTP 200, forwarded. Events, restaurants, routing and weather also returned ok. Next, verify the deployed mTLS path and enforcement with internal allowances.

Replacement checks passed locally with 673 offline tests, 17 deselected and five warnings. Ruff and mypy passed. No live vendor responses verified for these replacements.

### Phase 6 service identity and allowance checks

Issued four client identities from the existing local CA. All seven TableTonight roles passed a TLS fixture with separate service pools. A temporary gateway on 8446 with the local database and planner key returned 401 without a certificate, 403 for the search certificate and 200 from Frankfurter with the planner certificate. The temporary server stopped after verification. The existing demo processes still need a coordinated restart using [mTLS setup](README.md#mtls-for-services). Preserve any in-memory reservations first.

A separate isolated mTLS test used Open-Meteo with a one-request internal allowance and explicit block policy. First request returned 200 with temperature, second returned 403 LICENSE_QUOTA_EXCEEDED. Both live checks required network access outside the sandbox. Offline pytest passed 675 with 18 deselected and five warnings. Ruff and mypy passed after import formatting. Live policies remain unchanged. Next, verify Geoapify threshold behavior and service attribution with internal allowances.

### Phase 6 Geoapify follow-up

Added service targeting for shed rules with LG-E110 validation. The [isolated threshold run](docs/evidence/phase3_enforcement.md#phase-6-geoapify-thresholds) passed with three real lookups. Batch and partner calls were shed at 95%. At 100% the operator switch allowed one extra request before the 5% cap. Offline checks covered 80% caching and service attribution. Live caching remains precluded by policy v4. No deployed policies changed. Offline suite passed 677 tests with 19 deselected and five warnings. The final attribution assertions also passed separately. Ruff and mypy passed.

Next, verify Resend deferral and Groq downgrade under isolated allowances. Keep live email delivery subject to explicit recipient authorization.

### Phase 6 review of the other agent's work, Resend and Groq checks (2026-12-18)

Reviewed the other agent's uncommitted work against the repository, not its summary: service-targeted `shed` rules, mTLS certificate script, TableTonight changes (Tickets.dev, FreeRoute, Calendarific replacing Ticketmaster and OpenRouteService, already in commit `ff33071`), and the Geoapify threshold test. Offline suite 677 passed (19 deselected), ruff and mypy clean, the live Geoapify threshold test passed (three real lookups). One correction to its notes: the **active Geoapify policy is v3 (#4)**, not v4; v4 (#7) is approved but was never activated, so "policy v4" in the Geoapify follow-up refers to a policy that is not live.

Added `tests/integration/test_resend_groq_thresholds.py`: Resend critical traffic is deferred, not blocked (double only); a live Groq check shows the model downgraded at the 50% rule using two real requests. A first draft of the Groq test failed because its budget was exceeded by one call; that exposed the rule order (at 100% `on_limit` decides, not the downgrade rule), recorded in [phase3_enforcement.md](docs/evidence/phase3_enforcement.md). Details and the open items (live Resend deferral, PII decision for Resend, Geoapify v4 activation, the unreviewed Ticketmaster v1 still active) are in the Phase 6 notes above.

### Geoapify v4 activated (2026-12-18)

The user left the choice to me. Geoapify v4 (#7) is now active in observe mode, replacing v3 (#4). Its only difference from v3 is the pinned catalog digest (`catalog_sha256`); every other field is identical, and v4 was the version reviewed against both Geoapify documents. A live TableTonight plan afterwards returned location, restaurants, weather, events and routes all `ok`. Activation recorded as `console-admin`. The earlier note that "v4 is live" is now true.

### mTLS restart check (2026-12-18)

Gate restarted with `LG_MTLS_REQUIRED=true` and `--client-ca deploy/ca/root-ca.pem`; TableTonight restarted with `TT_CLIENT_CERT_DIR=deploy/ca`. Direct calls with the planner virtual key, measured: no certificate 401 `LG_MTLS_REQUIRED`; search-service certificate 403 `LG_MTLS_IDENTITY_MISMATCH`; planner-service certificate 200. A first test script showed 401 for all three because it did not present the certificate (its fault, not the gate's); an explicit `ssl.SSLContext` with `load_cert_chain` fixed it. Through the app, `/api/plan` returned every section `ok` and `/api/currency` returned a real rate. Test reservations held in memory by the earlier app instances were lost on restart.

### Ticketmaster policy #1 retired (2026-12-18)

Ticketmaster has no vendor row and no traffic since Tickets.dev replaced it. At the user's request, #1 was set to `superseded` with a review record (`retired`) and an audit entry, by a one-off script, because no retire action exists in the console or API. The audit chain verified after the change (86 rows, ok). A proper retire action is not built.

### Resend pii_allowed decision (2026-12-18)

The user chose to keep `pii_allowed: false` for Resend and asked me to proceed without choosing between refuse and redact. I chose **refuse** (a recipient address cannot be redacted and still be emailed).

Built: `backend/app/proxy/pii.py` (pure pattern detector for email, formatted phone and Luhn-valid card numbers in the query and body; it reports types only, never values) and a check in `execute()` for vendors whose active policy has `pii_allowed: false`. In enforce mode the request is refused with 403 `LG_PII_BLOCKED` and never sent. In observe mode it is sent and finding `PII_TO_VENDOR` (high) is recorded with the types only. Tests: `tests/unit/test_pii_guard.py` (14 tests: detector table, enforce, clean request, observe finding, `pii_allowed: true`). Two older defer tests send an email address and now set `pii_allowed: true` because they test deferral. Offline suite after the change: 692 passed, 20 deselected; ruff clean; mypy clean (69 files).

Limits: it does not detect names or free text, only the three patterns; the `pii_filter` redact guard is still not built; the path is not scanned. Resend is active in **observe** mode, so TableTonight's confirmation emails are still sent and now raise `PII_TO_VENDOR` findings; switching Resend to enforce would block the reservation email feature. The running gate must be restarted to load this code. Not run live against Resend.

### Tickets.dev terms checked against the vendor's pages (2026-12-18)

Read https://tickets.dev/docs, /pricing, /terms-of-service and /privacy-policy (all HTTP 200). Findings versus active policy #12:
- **Quota:** the policy has no quota, which matches the pages only partly. The events catalog is free with an API key and never spends a capture, but it has "per-minute and daily limits" whose numbers are not published. Paid captures (Starter $50/month for 1,000) are a separate meter and the app does not use them. 429 `rate_limited` carries `Retry-After`. Left unset and **still unverified**; measure or ask the vendor.
- **Caching:** no restriction is stated; terms section 2 allows storing and reselling the data. The policy's TTL 0 and `redistribution: false` are stricter than the terms (safe, not required).
- **Attribution:** not required; matches `require_attribution_header: false`.
- **Personal data:** not addressed for captured listings; `pii_allowed: false` kept.
- **Key:** required (`x-api-key`). The public key `tk_test_sandbox` returns fixtures, not live data. A live call through the gate returned 200 and 68,306 events with real-looking city values and no `tickets-sandbox` header, but the gate may not forward that header, so "our vault key is not the sandbox key" is likely but not proven; check the vault entry's source.
- **Coverage:** `/v1/events` takes only a free-text `query` (no city parameter); only some marketplaces are mapped.

### Groq and OpenWeather limits checked; OpenWeather draft #14 (2026-12-18)

Sources read: https://console.groq.com/docs/rate-limits, /docs/prompt-caching, https://openweathermap.org/price, /faq, /appid.
- **Groq `openai/gpt-oss-120b`:** the rate-limits table shows 10 requests/min, 100/day, 8K tokens/min, 200K tokens/day, matching active policy #9. The page does not say whether the table is the Free or Developer plan; confirm at https://console.groq.com/settings/limits. The "30 RPM" figure supplied by the user is not what the page shows for this model, so it was not applied. The 2-hour prompt cache is Groq's own; it does not change our cache TTL (0). The meter stays `requests`; there is no per-minute token meter, so 8K tokens/min is not enforced.
- **OpenWeather:** the app calls `data/2.5/weather` (free plan: 60 calls/min, 1,000,000/month). Active policy #5 carried the One Call figure (1,000/day, `hard_cap: true`). Overage on the free plan is not stated as billing; the account may be suspended after a warning email. One Call bills calls over 1,000/day (default dashboard limit is 2,000; setting it to 1,000 is the only protection, unverifiable from here). Pages state no caching rule and recommend at most one call per location per 10 minutes. Attribution is mandatory (FAQ).
- **Draft #14 (openweather v2, state draft, parent #5):** `monthly_quota` 1,000,000, `requests_per_minute` 60, `daily_quota` removed, `hard_cap` false (reviewer must confirm), cache TTL left at 0, rules and failover unchanged. Validator: no issues. **Not approved and not active**: policy #5 stays live until a human approves and activates #14. The attribution requirement is not represented in the policy (the field is a header check) and must be shown in the app UI.

### Decisions recorded (2026-12-18)

The user answered four open questions in chat:
- **OpenWeather:** draft #14 approved and activated in observe mode by `admin:sample` (the user's admin identity, used on their instruction). #5 is now `superseded`. Recorded this way because the user approved in chat, not in the console.
- **Groq:** the user confirmed 10 requests/min and 100/day for `openai/gpt-oss-120b`; policy #9 unchanged.
- **Cache TTL:** stays 0 for all vendors.
- **Resend:** stays in observe mode. The PII guard is built but not enforced for Resend.

### Gate reloaded and OpenWeather attribution shown (2026-12-18)

The gate (mTLS required, port 8443) and TableTonight (port 8000) were restarted to load policy #14. Live `/api/currency` returned a real rate and `/api/plan` returned location, restaurants, weather, events and routes all `ok`. TableTonight now adds "Weather data by OpenWeather (https://openweathermap.org)" to the attribution list whenever OpenWeather serves the weather (previously it was missing). `tests/unit/test_tabletonight.py`: 11 passed; ruff clean. Attribution text is still to be checked on the rendered page.

### Policy retire action built (2026-12-18)

`POST /api/licenses/{id}/retire` (console: `/api/console/licenses/{id}/retire`, admin only) takes an **active** policy out of service with no replacement. It needs a non-empty reason (422 `LG_REASON_REQUIRED`), sets the version to `superseded` (history kept), writes a `retired` review record and `license.retired` audit entry, and reloads the proxy's policy set so the vendor is refused with `LG_NO_POLICY` when `require_policy` is on. Non-active versions get 409 `LG_STATE_INVALID`. Tests: `tests/unit/test_retire.py` (3). Offline suite: 695 passed, 20 deselected; ruff and mypy clean. The Ticketmaster retirement (#1) was done before this with a one-off script; it is not re-run.

### Tickets.dev sandbox check and Resend deferral (2026-12-18)

- **Tickets.dev key:** `tickets-sandbox` added to the forwarded response headers. Our vault key through the gate returned HTTP 200 with no `tickets-sandbox` header. The public sandbox key `tk_test_sandbox` queried directly returned `total: 0` for "New York", while our key returned 68,306 events. The sandbox key and our key therefore return different data, so ours is not the sandbox key. The header is not set on this endpoint, so it cannot prove the key type alone.
- **Resend live deferral: not run.** Two blockers. (1) Resend is in observe mode, so the gate never defers; deferral only happens in enforce mode. (2) In enforce mode the PII guard runs first and refuses any request with a recipient address (`LG_PII_BLOCKED`), so a deferral test with a personal recipient never reaches the quota check. A live deferral test needs either a recipient with no personal data (a test address that is not personal) or a decision on `pii_allowed`. Deferral is covered by the offline integration test with the test double. Sending real emails to exhaust an allowance was not done.

### Resend demo send (option 2, 2026-12-18)

The user chose option 2: send to their own address, no exemption, observe mode. One reservation through TableTonight `/api/reserve` returned confirmation status `ok` with a Resend id (`01a2897d-faec-7b23-a423-eda4e48da4c0`). The gate recorded usage event `notify-service /emails` HTTP 200 forwarded, and finding `PII_TO_VENDOR` (high), with the type only. Inbox delivery was not checked (no mail access here). Live deferral is still not shown; it needs enforce mode and a non-personal recipient or a `pii_allowed` decision.

### Phase 6 acceptance checks run (2026-12-18)

Measured against the PLAN.md Phase 6 acceptance list:
- **Latency and success (measured):** 20 paired requests each to Frankfurter, direct versus through the mTLS gate on this machine, observe mode, no cache. Direct p50 286 ms, p95 297 ms, 20/20 succeeded. Gate p50 314 ms, p95 411 ms, 20/20 succeeded. Median paired difference 47 ms. This is one run of 20 requests to one vendor; it is not a load test.
- **Revoked key rejected (live):** a new planner-service key returned 200, then after revoke returned 401 `LG_KEY_REVOKED`. A request without a client certificate returned 401 `LG_MTLS_REQUIRED` earlier.
- **Planted legacy script:** `apps/tabletonight/legacy/refresh_venues.py` calls Geoapify directly with a fake placeholder key (never run). `lg scan apps/tabletonight/legacy --service legacy-venue-refresh --host geoapify=api.geoapify.com` reported `bypass` high, vendor geoapify, line 17, confidence `proven`, plus one `unresolved` low finding on the same line. It was run through the CLI only; it was not posted through `/api/audit/scan` and so is not yet in the console findings (that needs `LG_SCAN_ROOTS`).

**Phase 6 is not complete.** Not met or not shown:
1. Reconciliation of the planted script's unexplained usage against vendor-reported usage (needs real out-of-band calls and vendor usage data; not done).
2. Per-service totals reconciled to vendor-reported usage within a stated tolerance (not done).
3. Live Resend deferral (blocked, see above).
4. Playwright journey of TableTonight: done for plan and form validation (see below); the reserve-and-email step is not driven by the browser test.
5. Backups, metrics, alerts and a runbook (not done).
6. Tickets.dev quotas and Groq plan limits still unverified.

### TableTonight page and Playwright journey (2026-12-18)

TableTonight was API-only. Added a single static page (`apps/tabletonight/static/index.html`, served at `/`): plan form, weather, restaurants with walking minutes, events, a reservation form and an attribution footer. All vendor text is written with `textContent`. `tests/browser/test_tabletonight_browser.py` (real Chrome): (1) the page renders a stubbed plan and shows a vendor name containing markup as text, with no script run; (2) the reservation form blocks a bad email without calling `/api/reserve`; (3) a live test loads a real plan from the running stack and checks location and restaurants are `ok`, a restaurant is listed and attribution is shown. The live test is marked `network` and skipped when TableTonight is not running; it never submits the reservation form, so no email is sent. All 3 passed. The page was not checked for accessibility, mobile layout or the full reserve-and-email path in the browser.

### Runbook and backup script (2026-12-18)

Added `docs/runbook.md` (start/stop, backup and restore, chain verification, certificates, keys and policies, symptom table, what is not built) and `scripts/backup_db.py` (SQLite online backup into the gitignored `backups/`, then `integrity_check`; tests in `tests/unit/test_backup.py`, 2 passed). One real backup of `licensegate.db` was taken and passed the integrity check. The documented chain check ran on the live database: audit chain 94 rows ok, usage chain 130 rows ok. Not done: a restore drill, scheduled or off-machine backups, a metrics endpoint, alert delivery (email or Slack), master-key rotation. Phase 6 item 5 is therefore only partly met (backup script and runbook yes; metrics and alerts no).

### Metrics endpoint and policy alerts (2026-12-18)

- `GET /metrics` (admin token; 401 without it) returns Prometheus text: `lg_requests_total` by vendor, service and outcome, `lg_policies_loaded`, `lg_vendor_quota_pct`, `lg_uptime_seconds`. Checked live against the restarted gate: 200 with the token, 7 quota gauges. Test: `tests/unit/test_metrics.py` (also checks no virtual-key material appears).
- **Found and fixed a gap:** policy `alert` rules produced alerts in the policy engine, but the proxy never recorded them. A fired alert now becomes a `POLICY_ALERT` finding (medium), once per vendor, rule and UTC day (in-memory dedupe, so a gate restart can raise it again the same day). Test: `tests/unit/test_policy_alerts.py`. The earlier statement in this file that alerts "record" was not true until now.
- Not built: delivery of alerts by email, Slack or webhook (the rule's `channels` are not used); a Prometheus server or dashboard. Offline suite: 701 passed, 21 deselected; ruff and mypy clean.

### Reconciliation: what is possible with these vendors (2026-12-18)

The reconciliation monitor (`backend/app/analytics/headers.py`) compares vendor-reported counters with proxy-metered counts, but only when the vendor sends numeric `x-ratelimit-` / `ratelimit-` limit, remaining and reset headers, the limit equals the policy's quota and the reset is an epoch time in the contractual window. One real Geoapify call (test key, called directly with header names inspected) and one Frankfurter call returned **no rate-limit headers at all**, so automatic reconciliation cannot run for either. Groq and Resend send such headers but, per their documentation, with a duration or seconds-to-reset instead of an epoch, which the monitor rejects; that was read from the docs, not tested here. So the acceptance item "per-service totals reconcile with vendor-reported usage" cannot be met automatically with these free vendors.

Possible manual reconciliation: proxy-metered Geoapify requests in `licensegate.db` on 2026-12-18: 33 (30 returned 200). Compare with the usage shown on the Geoapify dashboard, bearing in mind that tests and one deliberate direct call made with the same key bypass this database and will make the dashboard higher. That difference is the "unexplained usage" the planted legacy script is meant to illustrate; it has not been compared against the dashboard because the dashboard figure is not available to me.

### Phase 6 open items (deferred by the user on 2026-12-18; they do not block Phase 7)

1. **Live Resend deferral:** needs enforce mode and either a non-personal recipient or a decision to set `pii_allowed: true` (needs a reviewed policy and a check of Resend's terms). Deferral is covered only by the offline test with the test double.
2. **Alert delivery:** fired alerts are recorded as `POLICY_ALERT` findings but not sent. Needs a channel (email, Slack or webhook) and an address from the user.
3. **Reconciliation:** automatic reconciliation cannot run with Geoapify or Frankfurter (no rate-limit headers). Manual comparison with the Geoapify dashboard (33 proxy-metered requests on 2026-12-18) still needs the dashboard figure from the user. The planted legacy script is found by the scanner but its usage is not reconciled.
4. **Unverified vendor facts:** Tickets.dev free-catalog limits are unpublished; Groq plan limits (10/min, 100/day for `openai/gpt-oss-120b`) need confirming at console.groq.com/settings/limits; OpenWeather `hard_cap` is false pending the user's plan confirmation; cache TTL is 0 for all vendors.
5. **Not built:** scheduled and off-machine backups and a restore drill, master-key rotation, a Playwright drive of the reserve-and-email path, SSE feed, SSO, hosted CI.

## Phase 7 record (started 2026-12-18)

### Scene 1: day one (built)

- **Developer token:** `LG_DEV_TOKEN` (new setting, unset by default) can only call `POST /api/dev/sandbox-key`. It is not an admin token (a test checks it gets 401 on `/api/keys`).
- **Sandbox key:** `env=dev`, `priority=batch`, expires after `LG_SANDBOX_KEY_DAYS` (7), audited as `key.issue_sandbox`. Each sandbox key has a daily cap `LG_SANDBOX_DAILY_REQUESTS` (25), then 429 `LG_SANDBOX_CAP`. The cap counter is in memory and resets when the gate restarts.
- **Production allowance:** requests from `dev` keys are not recorded on the vendor meters (test: `daily_used` stays 0). They still spend the real vendor's quota, since the vendor sees them.
- **mTLS:** `dev` keys skip the service-certificate identity check (laptops have no service certificates); the gate's own server certificate is still verified by the client. Production keys still need the matching certificate (tested).
- **CLI** (`backend/app/devcli.py`, dispatched from `lg`): `lg login --gate-url https://... [--ca file]` saves the URL (https only) in `~/.licensegate/config.json`; `lg init --team T --service S` reads the token from `LG_DEV_TOKEN`, writes the key to `.lg/sandbox.env` and adds `.lg/` to `.gitignore`, prints only the key prefix; `lg dev -- <command>` runs the command with `LG_GATE_URL`, `LG_CA_BUNDLE`, `LG_VIRTUAL_KEY` set. The token is never written to disk.
- **Verified:** tests `test_sandbox.py` (4) and `test_devcli.py` (3); offline suite 708 passed, 21 deselected; ruff and mypy clean. Live: against the running mTLS gate, `lg login`, `lg init` and `lg dev` (in a scratch folder with a scratch home) issued a key and a real Frankfurter request through the gate returned 200.
- **Not covered:** the allowed-environments guard. Active policies list only `prod`, so in enforce mode a `dev` key would be refused by the environment guard; sandbox use works in observe mode. Whether vendors permit non-production use is a per-vendor question for review. The live gate now runs with a throwaway `LG_DEV_TOKEN` generated for this check; set your own in `.env` to keep the feature on.

Scene 2 - Ran the licensegate-sandbox hook command with the installed CLI against a temporary Python file. Direct Geoapify bypass at lookup.py:2:1 returned 1. Applying the reviewed ID returned 0 and an independent rescan reported 0 findings. No scanned code ran. The test covers stale IDs and CRLF preservation. The five labeled flow rules measured 100% precision and recall on each of the Python, JavaScript and TypeScript corpora. Offline suite passed 709 tests with 21 deselected and 5 warnings. Ruff and mypy passed. Actual Git hook installation and IDE execution remain unverified.

Scene 3 - Updated the PR host list to match TableTonight and removed the checkout directory from annotation paths. Ran the workflow comparison step with Git Bash and the installed CLI on temporary copies of tracked files. A direct Geoapify call at lookup.py line 2 produced an error annotation and exit 1 in 14.77 s. Routing through the sandbox produced exit 0 in 14.44 s. The regression test also covers unchanged findings, cache TTL, AI forwarding and TLS. Host-only scans lack approved vendor terms, so cache and AI findings remain advisory. The helper runs from the trusted base revision. Hosted annotations, artifact upload and branch protection remain unverified.

Scene 3 verification passed with 710 offline tests, 21 deselected and 5 warnings. Ruff, mypy and git diff --check passed. The strengthened SARIF severity assertions also passed separately.

Scene 4 - Added a daily allowance proposal, read-only SQLite preview, PR summary and authenticated review intake. A local 24-hour replay on Geoapify v4 with a test daily allowance of 2 covered 33 recorded requests, 0 actual refusals and 31 simulated refusals, without truncation. Rendered the aggregate PR summary locally. No live draft, policy change or external publication. The runner shows author-supplied counts. Local submission recomputes the replay. Offline tests covered altered counts, reviewer confirmation, approval, observe-first activation, enforcement and stale-parent rejection. Hosted summary and real approved rollout remain pending.

Scene 4 verification passed with 712 offline tests, 21 deselected and 5 warnings. Ruff and mypy passed. Parsed the workflow YAML and ran the summary helper on a temporary packet generated by the installed CLI.

Scene 5 - The user selected Open-Meteo Geocoding. Added the separate catalog and PR host mapping. Compiled [terms](https://open-meteo.com/en/terms) with the configured model and submitted draft #15 v1 for review. The digest matched the local catalog. No validator errors. Eight fields require confirmation, including the hard-cap assumption. The [pricing page](https://open-meteo.com/en/pricing) lists 300,000 calls per month. Independent quota pools for weather and geocoding are unverified. The [API reference](https://open-meteo.com/en/docs/geocoding-api) identifies GeoNames and the free endpoint. See README for the review checklist. Offline rehearsal used scripted terms, a test-only vendor and a temporary database. Verified digest confirmation, activation, service key issuance, proxy response and rejection of a modified catalog. Human-approved #15 was verified active in observe mode. Registered the credential-free geocoding host via the gate (201). Issued a five-minute search-service key for discovery in prod, the only allowed environment. One mTLS GET /v1/search returned HTTP 200 and matched London. Usage event 132 recorded forwarded. Revocation returned 200 and the key was verified inactive. Existing TableTonight credentials and discovery routing were unchanged. Total onboarding elapsed time was not measured.

Scene 5 verification passed with 713 offline tests, 21 deselected and 5 warnings. Ruff and mypy passed. Five labeled flow rules measured 100% precision and recall on each of the Python, JavaScript and TypeScript corpora.

Scene 6 - Runtime finding #1 reported a Frankfurter deprecation. Usage #19 was a nearby planner-service GET /v1/latest. This is a candidate correlation because the original record had no event ID. New direct lifecycle findings include the usage ID. Restored the separate DriftPilot checkout at dbdab46. Its native scanner did not identify the gate wrapper. With the generated syntax-only index, DriftPilot reported one old endpoint call before the change and none after it. Dynamic calls remain outside coverage.

Migrated TableTonight currency lookup to [Frankfurter v2](https://frankfurter.dev/) with the ECB provider, preserving the response shape. Live mTLS event #133 returned 200, #134 timed out with 504 and #135 returned 200 on retry. The updated in-process handler returned USD to EUR 0.93423 for 2026-12-18. Existing long-running processes were not restarted. The migration was written locally. DriftPilot 0.1.0 has no deprecation event type and did not generate the fix. Local review patch at `.driftpilot/frankfurter-v2.patch`. No hosted PR or commit. Finding remains open.

Scene 6 verification passed with 717 offline tests, 21 deselected and 5 warnings. Ruff, mypy and git diff --check passed. Applying the migration patch to temporary copies from HEAD reproduced both changed files. Five flow rules measured 100% precision and recall on each labeled Python, JavaScript and TypeScript corpus. Those metrics do not cover wrapper matching.

Scene 7 - Compared nine current TableTonight Python gate.call sites with HEAD. The Frankfurter replacement added one and removed one, so net modeled requests were unchanged. The estimator assumes 100 daily executions per site and 30 days per month. Checked all ten request quota snapshots against active approved policies. A seeded Geoapify addition produced +100 requests/day and +3.33% daily quota. Ran the workflow shell locally and exercised comment creation, update, clearing and stale-head handling with simulated GitHub API responses. No hosted comment was posted. Base branch publication and hosted verification remain pending.

Five in-process host-mode scans of apps/tabletonight took 0.1437, 0.1181, 0.1230, 0.1560 and 0.1412 seconds under the one-second local target. Three findings each. The five labeled scanner flow rules measured 100% precision and recall for Python, JavaScript and TypeScript. These metrics do not measure traffic estimates. Offline suite passed 721 tests with 21 deselected and 5 warnings. Focused Scene 3 and 7 tests passed after the reporting refinements. Ruff and mypy passed.

## Phase 4 verification follow-up

The tests workflow now reports all five M2 rules for Python, JavaScript and TypeScript. Local precision and recall were 100% for all 15 rows on 52 files per language. The summary command accepted the full output and rejected a missing TLS label. See [M2 evidence](docs/evidence/scanner_m2.md). Offline pytest passed 643 tests with 16 deselected and one warning. Ruff and mypy passed.

Hosted CI publication and a live DriftPilot handoff remain unverified. The three Phase 4 acceptance checks passed locally.

### Original Phase 4 handoff
Scanner, reconciliation and forecasting (PLAN.md Phase 4): start with M1 (language-neutral IR, Python frontend, vendor catalog, config resolver, `bypass` and `credentials` rules, vault fingerprints) and the labeled corpus of at least 150 cases with the precision and recall gates. Reconciliation can reuse `MeterStore` and the `Rate-Limit-*` response headers already passed through by the proxy. Before that, if the team wants: add real OpenWeather and Open-Meteo failover adapters and a per-service meter dimension (gaps 3 and the adapter note above).

## Session log

- 2026-12-18 — Verified local Settings loads require_policy as true. The focused proxy test passed (403 LG_NO_POLICY, no outbound request to the test double). No running run_gate.py or uvicorn app.main Python process was found. No restart or environment edit was needed.

- 2026-12-18 — Added tests/integration/test_weather_failover.py. LG_TEST_OPENWEATHER_KEY is present in .env. Live run returned OpenWeather 401 then Open-Meteo 200. The test-only 50% threshold on a two-call budget routed the second request to the backup. Both meters showed one call and the metric temperature mapping passed. The test remains failing until OpenWeather accepts the credential. Retry after checking account activation and Current Weather access. No production policies or adapters were installed.

- 2026-12-18 — Phase 3 latency follow-up. The proxy now reads the virtual key, primary and eligible active backups in one query per request. Deferred replay and changed policies use a separate target lookup. Invalid keys still return 401 for missing vendors. Offline pytest passed 258 tests, 15 deselected. Ruff and mypy passed. The 95% run measured 2.903 ms added p50 after the change versus 5.360 ms before. Both runs used doubles. See [measurement details](docs/evidence/phase3_enforcement.md). Live weather failover remains unverified. No OpenWeather test key was found in the checked configuration. Use approved vendor policies and a small internal allowance for live verification.

- 2026-12-18 — Phase 3 follow-up. Both 150-request proxy runs returned 150 HTTP 200 responses. At 95% the first 95 calls reached the primary and the next 55 reached the backup. At 50% the split was 50 and 100. Both meters matched. Separate route benchmark measured 4.25 ms added p50 with SQLite and a vendor double. Failover-specific latency remains unmeasured. Offline pytest passed 258 tests with 15 network/LLM tests deselected. Ruff and mypy passed. Next, measure latency during failover and retain the real-vendor evidence requirement before claiming acceptance.
| Date | Agent work | Result |
| :--- | :--- | :--- |
| 2026-12-17 | Plan consolidated into PLAN.md, AGENTS.md written, git initialized | Docs only |
| 2026-12-18 | Phase 1 built and tested | 61 passed, 1 skipped (Geoapify, no key) |
| 2026-12-18 | Phase 2 built; real Groq and real vendor pages used | 183 passed, 1 skipped; 5 real-LLM tests passed |
| 2026-12-18 | Phase 3 built: meters, pure decision engine, cache, deferral, failover adapters, operator controls, observe/enforce, token metering | 257 passed (non-network), 9 network passed, 1 skipped; real Open-Meteo enforcement; overhead measured. Evidence: `docs/evidence/` |
| 2026-12-18 | Real vendor PDFs (Ticketmaster, Geoapify) compared with manual extraction | Quota, burst, hard_cap, attribution matched. Hardened: numbers the model computes itself (e.g. 5/s to 300/min) get confidence 0. `compile_doc.py --file` is repeatable to merge documents into one draft (pages renumbered continuously). 190 unit tests pass |

### Vendor PDF findings (what the parser cannot capture yet)
- Ticketmaster: `Rate-Limit-*` response headers and the 24 h removal duty have no schema field. Caching, AI forwarding and PII are not in the API docs, so they stay flagged.
- Geoapify: the meter is credits but the schema only has `requests` (1 request = 1 credit for simple calls; isochrone and tile costs are on a page not supplied). Terms allow suspension or overage charges while the pricing page says limits are soft: reviewer must decide `on_limit`. Terms ban splitting requests across several accounts. Terms say production use is limited while pricing says it is allowed: flagged.
- Not yet checked: OpenWeather, HeiGIT (OpenRouteService), Open-Meteo PDFs.

Console access for Scene 5 - Edge rejected the local CA, then timed out on port 8443 after the CA was trusted in the Windows user store. Started scripts/console_bridge.py on loopback 9443 with TLS on both legs and no upstream client identity. Edge loaded https://localhost:9443/console/ and its CSS and JS with HTTP 200 and rendered two inputs. Sign-in and policy approval were not performed. The gate still runs on 8443. Restart the bridge with .venv\Scripts\python scripts/console_bridge.py if needed. Ruff and mypy passed for the bridge.

Publication - User authorized committing and pushing the Phase 7 work. Last offline verification passed 721 tests. Hosted checks remain pending. Excluded unrelated .claude settings and all ignored local secrets and state.

Hosted verification - Commit c595784 passed tests workflow run 50341415702. All job steps succeeded, including lint, mypy, deploy configuration, CLI/SARIF checks, metrics, unit tests and the network test step. Created draft PR #1 at https://github.com/lohith889/LicenseGate/pull/1 with a deliberate bypass and an added gate call to exercise quota reporting. PR remains unmerged. Initial API check showed no PR workflow runs or comments yet. Main branch protection API returned 404.

Hosted PR evidence - Draft PR #1 first revision 5e8b98c failed LicenseGate PR run 50342630760 as expected. Annotation identified apps/tabletonight/phase7_verification.py line 5, LicenseGate bypass. SARIF artifact licensegate-sarif was uploaded (1975 bytes). quota-comment passed and posted comment 7847225398 with +100 requests/day and +3.33% Geoapify daily quota. Updated the PR to 6bbc905 with the bypass removed and a locally generated aggregate policy packet. LicenseGate PR run 50343099410, Policy review run 50343099349 and tests run 50343099339 all completed successfully. Comment retained the same ID after update. PR remains draft and unmerged. Branch protection is not verified as enforced (main protection endpoint returned 404). Scene 6 fix PR remains pending. Running app restart was completed in the later acceptance check. PROGRESS.md updates from this verification are local and uncommitted.

Tasks 3 to 6 acceptance review - Restarted TableTonight on 8000 with service certificates. The running /api/currency handler returned USD/EUR 0.93423 dated 2026-12-18; usage #136 confirms /v2/rates HTTP 200. This restart clears in-memory reservations. Restarted the gate on 8443 with LG_MTLS_REQUIRED=true and LG_REQUIRE_POLICY=true to load the proposal API. The restart resets in-memory meters. SQLite backup licensegate-20261218T165836Z.db passed integrity checks beforehand.

The user explicitly approved a 2,900 daily Geoapify allowance and observe-to-enforce rollout in chat. Proposal #16 v5 retained the terms, rules and limit action from #7 v4. Its recomputed 24-hour replay covered 33 requests with 0 simulated refusals and no truncation. Confirmation, approval, observe activation and enforce transition were audited as operator-chat-approved. Observe check #137 and enforce check #138 both returned 200 through mTLS. The policy is active/enforce. Audit chain verified 110 rows and usage chain verified 138 rows. The original hosted policy packet used allowance 2; it was workflow evidence, not the approved rollout. The local quota snapshot now records policy v5 and its unchanged contractual daily quota of 3,000.

See docs/evidence/phase7_acceptance.md for the acceptance matrix. Phase 7 stays in progress because merge enforcement, the deprecation fix PR and complete scene timing evidence are outstanding. No acceptance criterion was waived. These changes are local and uncommitted.

Acceptance review verification - 22 focused tests passed across currency handling, policy rollout, quota estimates and sandbox isolation. Ruff passed and git diff --check passed. Earlier full offline suite passed 721 tests. No application code changed during this acceptance session.

Workspace cleanup - Removed 20 generated Python and tool cache directories within the project, excluding environments, dependencies, the separate DriftPilot checkout and retained evidence. Archived the superseded project plan under docs/archive/local/ and moved the older root hand-off YAML to .driftpilot/legacy-lifecycle.yaml. Ignored the local archive and .claude/settings.local.json. Added docs/workspace.md and linked it from README. Preserved source, pending changes, database, environment files, certificates, backups, vendor documents, frontend build and DriftPilot installation. Verified TableTonight health and console both returned HTTP 200. Required local resources remain present and git diff --check passed. No application logic changed, so the test suite was not repeated. These updates are local and uncommitted.

Demo preparation interrupted - Added date, holiday, currency and concierge controls to the TableTonight static page before the user paused execution. These code changes remain local and uncommitted and have not received complete verification. Collected the completed browser command output after interruption. The real plan reported location, restaurants, weather, events and route all ok in 13.3 s. The currency control displayed 50 USD = 46.71 EUR in 0.57 s. Concierge output reached the browser, but printing its Unicode text failed in the Windows terminal. Do not count that command as a passing complete journey. Holiday output and final counts were not printed. No real email was sent.

Demo plan correction - User requires all configured real vendors to remain available and permits only an additional demonstration vendor for simulated features. Updated PLAN.md Section 8 accordingly. Preserve real policies and keys during demonstrations. Use the existing isolated automated-test doubles for quota spikes and failure behavior. The user chose isolated reservation/email tests. No further code changes were made in this planning update. Existing Geoapify #16 enforce policy with a 2,900 daily allowance remains as previously approved. No limit was changed for this demo. Next step is the read-only vendor preflight, followed by the real journey and clearly labeled isolated feature demonstrations. Deferred Phase 7 acceptance gaps remain open.

## Demo session record (2026-12-18)

Executed PLAN.md Section 8 steps 1–7 phase by phase with user approval. All 10 configured real vendors and approved policies remained available and unmodified (Geoapify `#16` v5 `enforce`, 2,900 daily allowance; 9 others `observe`; Resend `#8` v1 kept as `observe`, `pii_allowed: false`, no live email sent).

- **Step 1 (preflight, read-only):** TableTonight (`8000`), mTLS gate (`8443`), and console bridge (`9443`) all returned 200; 10/10 vendors active with 10/10 loaded policies; `usage_events`: 146, `audit_log`: 110, `vendor_certificates`: 9 (`open-meteo` missing prior to Step 2).
- **Step 2 (real TableTonight Chrome journey + small mTLS checks):** `New York City`, `2026-12-25` — plan `28.04 s` (`location`, `restaurants` [10], `weather` [7.6°C], `events` [10], `holidays` [Christmas Day] all `ok`; `route: error` due to real upstream FreeRoute `504 LG_UPSTREAM_TIMEOUT` after `15,487 ms`); currency `50 USD = 46.71 EUR` (`0.42 s`); concierge replied (`2.73 s`, UTF-8 clean); 1 browser console `404` (URL not logged). Direct mTLS checks: `open-meteo` 200 (`2,959 ms`, cert captured -> 10/10), `open-meteo-geocoding` 200 (`3,076 ms`). Recorded `usage_events` `#147`–`#156`.
- **Step 3 (simulated/isolated reservations, Resend defer & PII):** `29 passed, 2 deselected` (Resend double `200/200/200/202/202`, meter 3, 2 sealed deferred). Added `test_reservation_form_submits_and_renders_status_without_sending_email` to `tests/browser/test_tabletonight_browser.py` (`3 passed, 1 deselected`, `ruff` clean). Real Resend left untouched by user decision.
- **Step 4 (attribution, review, validator, RBAC):** Read-only attribution & lifecycle snapshot (`policy_reviews`: 81, `licenses`: 16, `audit_log`: 110). Isolated validator/review/retire/console tests: `69 passed`. Fixed gap: generated distinct `LG_VIEWER_TOKEN` and `LG_REVIEWER_TOKEN` in gitignored `.env` (placeholders added to `.env.example`), restarted port `8443` gate, and verified live RBAC on `https://localhost:8443/api/console/*` (`viewer`: 200/200/403/403; `reviewer`: 200/200/403; `admin`: 200/200/200; logout -> 401; token redaction check passed).
- **Step 5 (simulated/isolated thresholds & failures):** `90 passed, 1 deselected` (`decide` p50 `0.2279 ms`, p95 `0.3812 ms`; in-process route added p50 `2.77 ms`; failover 50%/95% added p50 `2.270/2.219 ms`; forecast test `8.33–10.0–12.5` days). Live Frankfurter latency measured: cold direct `73.7 ms` vs gate mTLS `2,677.8 ms`; warm 10 paired calls direct p50 `27.2 ms` (p95 `30.7 ms`) vs gate p50 `171.7 ms` (p95 `473.8 ms`), median diff `144.2 ms`. Confirmed Frankfurter sends no rate-limit headers (`reconciliation` remains unavailable automatically for Geoapify and Frankfurter).
- **Step 6 (certs, audit, scanner, forecast, API-BOM, isolated TLS):** `/api/audit/verify` OK (`audit_log`: 116 rows, `usage_events`: 173 rows); API-BOM 200 (10/10 certs `valid`, `pinned: false`, redaction check passed; open findings: `frankfurter` `UPSTREAM_DEPRECATION`, `resend` `PII_TO_VENDOR`); forecasts: 8 `insufficient_history` (in-memory samples reset on restart), 2 `unsupported`. Read-only `lg scan`: `apps/tabletonight/legacy` (1 proven high bypass + 1 unresolved), `sample_bad_repo` (1 proven high bypass linked to `deploy/k8s.yaml:3`). Isolated TLS/audit/BOM/redaction/backup/no-doubles tests: `49 passed, 1 deselected`.
- **Step 7 (developer workflow & PR evidence):** `test_sandbox`, `test_devcli`, `test_scene2`–`test_scene7`: `19 passed`. `scripts/check_no_doubles.py`: passed (`24 files checked`). Five in-process `scan()` runs on `apps/tabletonight`: `0.0360–0.0580 s` (`< 1.0 s` target, 1 finding `gate.py:48 tls unresolved`). Hosted PR #1 evidence referenced from `PROGRESS.md` & `docs/evidence/phase7_acceptance.md` (no new hosted push/PR run).
- **Remaining / deferred gaps:** live Resend `defer` (kept `observe`, `pii_allowed: false`); automatic reconciliation on Geoapify/Frankfurter (no rate-limit headers); `LG_DEV_TOKEN` unset in `.env`; alert delivery (email/Slack/webhook); branch protection enforcement on `main`; Scene 6 deprecation fix PR; full timed acceptance scripts; PostgreSQL/Redis (no Docker); Tickets.dev/Groq/OpenWeather vendor plan confirmations; `pinned: false` on live vendors; live `badssl.com` check not re-run during Step 6; one browser `404` during Step 2 (URL not logged); FreeRoute timed out once during Step 2 (`504`).

## Interactive console onboarding & Peak Night Sweep (2026-12-19)

- **Phase 5 console gap closed:** Added admin-only `POST /api/console/vendors`, `POST /api/console/licenses/compile`, `POST /api/console/licenses/compile-pdf`, and `POST /api/console/licenses/{id}/re-extract` in `backend/app/api/console_ops.py` plus the **Onboard vendor & compile policy (LLM)** panel and **Re-run extraction** button in `frontend/main.jsx`. Rebuilt `frontend/dist`, verified `ruff`, `mypy`, and `test_console.py` (6 passed), and restarted the `8443` gate.
- **Peak Night Sweep (user-approved demo carve-out in PLAN.md Section 8):** Added isolated simulator service `tests/doubles/peak_rush.py` (`127.0.0.1:8899`, temp SQLite DB, real LicenseGate `create_app()` + `decide()` + `EchoVendor`, 20-request quota, 80% `alert`+`enable_cache`, 95% `shed` of `analytics-batch` & `partner-widget`, 100% live switch between `block`, `allow_overage` +20%, and `defer`). Added optional `TT_PEAK_SWEEP_URL` forwarding routes in `apps/tabletonight/app.py` / `main.py` and the **Peak Night Sweep (Deep Venue Search)** UI panel in `apps/tabletonight/static/index.html`. Real vendors, keys, and `licensegate.db` are untouched. Verified: `ruff` clean, `mypy` clean (7 files), `scripts/check_no_doubles.py` passed (24 files checked), `test_peak_rush.py` passed (1), `test_tabletonight.py` (12) + `test_tabletonight_browser.py` offline (3) passed, and live smoke check `http://127.0.0.1:8000/api/peak-sweep/status` returned `ok`.


### 2026-12-19 Console overview redesign

TableTonight styling follow-up supersedes the restart note below. Port 8000 returned HTML but 404 for CSS, skyline and fonts. Embedded assets in index.html with `node scripts/build_tabletonight.mjs`. Rerun after editing the CSS, fonts or skyline. Chrome verified the running app loaded the paper background, illustration and all three font families without a restart.

TableTonight editorial redesign completed. See [desktop](docs/tabletonight-desktop.png) and [mobile](docs/tabletonight-mobile.png). Local fonts, original skyline, schematic dotted map and responsive dining, events, reservation and planning tools are served under /static. Restart TableTonight to load the new mount. Reservations remain in memory. Verified 16 offline tests including four Chrome journeys, Ruff and app type checks. Live network test excluded. No vendor requests or real emails sent.

Restored the all-services network graph below the focused API graph. It uses the full recent feed with independent selection, replay and resume controls. Production build and Chrome regression passed at 360, 820 and 1440px.

Proxy flow now focuses on a single API with one branch per observed key and caller identity. Verified in Chrome on a copy of 200 recorded events. Frankfurter showed three keys across two teams and venue-burst showed four across four teams. Browser regression passed and mobile page width was 360px at a 360px viewport. No changes to key permissions or vendor calls.

Replaced the Proxy flow event table with interactive service/key and API branches, a decision node, local replay and request navigation. Reviewer/admin key tags are short domain-separated hashes of stored digests. Checked a copied 200-event feed in Chrome and mobile page width at 360px. Seven focused tests and Ruff passed. Restart the gateway for fingerprint support. No live vendor calls.

Added Proxy flow for reviewers and admins and placed it first in the Section 8 demo. Numeric key IDs link service requests to the Keys table. The feed separates observed requests from documented TableTonight role assignments. Tested seven browser and console cases, Ruff and console type checks. Chrome showed 200 recorded events across 13 vendor groups in a temporary database copy, including demo traffic. Verified key attribution and navigation to Traffic. No fresh vendor requests, key changes or running gateway restart. Restart the gateway to serve the expanded feed.

Increased responsive heading, metric and caption sizes. Rebalanced overview card spacing and fixed the rule timeline connector and mobile heading gap. Inspected Chrome desktop and mobile previews with copied data. Production build and two focused tests passed with one warning.

Updated the remaining quota arc from purple to warm orange (#E87530). Production build passed. Visually checked Chrome previews at 0% and 80% with isolated data. White threshold dots and usage colors remain unchanged.

Geoapify gauge follow-up. Switched to an outlined SVG track with proportional fill, inline counts and separate threshold labels. Checked isolated Chrome previews at 0%, 80% and 100% with test values at 1320, 360 and 820 px. Corrected the left cap after visual inspection. Browser and limits tests passed before the cap adjustment. Live meters unchanged.

Follow-up UI regression pass covered all six admin tabs at 360, 820 and 1440 px in Chrome. Fixed stretched mobile navigation, timeline gaps and label spacing, decision legends, chart sizing and bar shapes. Checked Overview and Traffic visually with a temporary copy of local data. Production build and browser test lint passed. Console browser, console API and limits tests passed (8 tests, 1 warning). Other browsers, full suite and live providers remain unchecked.
Adapted the reference in frontend/DESIGN.md. Bundled Outfit and rebuilt the responsive overview with grouped traffic, request navigation, vendor quota gauge, policy timeline, cache ratio and activity chart. Checked request navigation and vendor switching against a temporary data copy. No horizontal page overflow at 340, 390, 820, 1150 and 1440 CSS pixels. Removed fixed shed percentage labels and unsupported alert claims. Vite production build passed. Console browser and limits overview tests passed (2 tests, 1 warning). Full suite and live vendor calls remain unverified in this pass.

### 2026-12-19 TableTonight "Box office" front-end redesign

Front end only. `git diff` shows no change to `backend/`, `apps/tabletonight/app.py`, `gate.py` or `main.py`. The page's API calls and render logic are unchanged except for one added pause handler, which a diff of the `<script>` block against `HEAD` confirms.

- **Why:** the earlier page matched the common AI-generated tells: a cream background with a serif display face and wine accent, the italic "*&* *after.*" swap, numbered eyebrow labels, cards around every group, and no photography.
- **What:** dark masthead and hero with a marquee bulb row. Two rows of photo ticket stubs drift across the hero; they pause on hover and with a "Pause tickets" button, and stop under reduced motion. Below that are the plan bar, a status line in Courier, results in ruled columns (event names shown as ticket stubs), a dark box-office band (reserve, concierge, budget), the gateway demo strip and the footer. Fonts are Big Shoulders, Public Sans and Courier Prime. The Instrument Serif, Plus Jakarta Sans and JetBrains Mono files and `skyline.svg` were removed. Design rules are in [apps/tabletonight/DESIGN.md](apps/tabletonight/DESIGN.md).
- **Photos:** eight AI-generated images (Figma `generate_image`). Canva's generator returned only a 200 px preview, so Figma was used. They are cropped and saved as WebP; [CREDITS](apps/tabletonight/static/img/CREDITS.txt) lists the prompts. The tickets show category words only, and the footer says the photos are AI-generated.
- **Measured weight:** `index.html` is 170,551 bytes with the fonts inlined. The photos are 223,192 bytes for both sizes. A 1x display loads the 320 px set (59,118 bytes) and a 2x display loads the 640 px set (164,074 bytes).
- **Tests:** `tests/browser/test_tabletonight_browser.py` has the new background value, a check that the ticket photos load in place of the skyline data URI, and two new tests (pause, reduced motion). No-overflow checks now also run at 375 px. The offline browser tests pass (6). The full offline suite gave 726 passed, 21 deselected. Ruff is clean on `tests/browser` and `scripts`.
- **Live test:** it read `#plan-status` with `inner_text` inside a closed `<details>`, which always gives an empty string. This was broken before this change and is now fixed to read `textContent`. It still fails here because the running app on port 8000 answers `location: not_configured`, with every other section skipped: that process runs without TableTonight's virtual keys. The app was not restarted. That process already serves the new page and `/static/img` without a restart.
- **Figma review file:** "TableTonight – Box office redesign" (https://www.figma.com/design/pewpxocXukWFnLR8wZtQQy) holds the eight source images and the desktop (1280) and mobile (375) frames in their initial state, before a plan loads. Figma AI credits were used for the images.
- **Not verified:** other browsers, screen readers, a live plan rendered in the new layout, and keyboard order beyond reading the DOM order.

- **Follow-up (2026-12-19):** the "Pause tickets" button was removed at the user's request. The strip still pauses on hover and stops under reduced motion. There is no keyboard or touch pause control, so WCAG 2.2.2 is not met for the strip. The pause test was replaced by a hover test.
