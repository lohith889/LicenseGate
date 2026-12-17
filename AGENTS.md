# AGENTS.md: Instructions for coding agents working on LicenseGate

Read this file first, then [PLAN.md](PLAN.md), then [PROGRESS.md](PROGRESS.md) (current phase, evidence, gaps, next step). Update PROGRESS.md at the end of every session. `PLAN.md` is the single source of truth for what to build. `licensegate_project_plan.md` is superseded history; do not build from it.

## 1. What this project is
LicenseGate is an active API and license control plane: an LLM-assisted compiler turns vendor contracts into human-approved, vendor-specific policies; an egress proxy enforces them; a static scanner and runtime audit find violations; a console shows and controls everything. The proof is **TableTonight NYC**, a real application built on real vendor APIs, run locally.

## 2. Non-negotiable rules
1. **No LLM in the data plane.** Live request decisions are the pure function `decide(request_ctx, meter_state, policy)`. The LLM runs only offline in the compiler. Never add a model call, network call or disk/YAML read to the request path.
2. **Nothing unapproved goes live.** The proxy loads only policy versions in state `active` that a human approved. Never write a draft to Redis or worker memory.
3. **TLS is never optional.** Never pass `verify=False`, disable hostname checks, downgrade below TLS 1.2, or accept an `http://` vendor URL. All outbound HTTP goes through the single `httpx` client factory. Certificate failures fail closed.
4. **Secrets stay secret.** Vendor keys are encrypted at rest (reversible, needed to call vendors). Virtual keys and scanner fingerprints are hashed (HMAC). Never log, print, return, commit or put in test output any raw vendor key, virtual key or master key. Redact in errors and `usage_events`. Use `.env` files that are gitignored and provide `.env.example` with placeholders only.
5. **No mock vendors outside tests.** Test doubles live under `tests/doubles/` and are used only by automated tests. The deployed stack, the demo and acceptance runs use real vendors. A CI check must fail if deploy config references a double.
6. **Real data, honest claims.** Do not fabricate vendor responses, usage numbers, benchmark results or test outcomes. Do not write "zero", "exact", "guaranteed" or "instant" in code comments, UI text or docs unless it is logically true. Report measured numbers as measured.
7. **Closed action catalog.** Policy actions are only: `alert`, `enable_cache`, `throttle`, `shed`, `failover`, `downgrade_model`, `block`, `require_approval`, `allow_overage`, `defer`. Do not invent new ones without updating PLAN.md and the validator.
8. **The validator is the safety net.** Any rule that contradicts `legal_invariants` or transport rules (for example caching with `max_cache_ttl_seconds: 0`, `block` without `hard_cap`, non-HTTPS URL) must be rejected with a coded error (`LG-E…`/`LG-W…`, see PLAN.md 4.2). Add a test for each code.
9. **Blocking is an operator decision.** Never hard-code "block at 100%". Behavior at the limit comes from the vendor's `on_limit` setting and criticality.
10. **Never execute scanned code.** The scanner parses only. Archive and git intake must resist path traversal, oversized inputs and SSRF (HTTPS only, no private or loopback ranges).
11. **Audit everything that changes state:** policy decisions, key issue/rotate/revoke, limit-behavior changes, overrides, suppressions, role changes. Entries are append-only and hash-chained.
12. **Unverified vendor facts stay flagged.** If a vendor limit or term is marked unverified in PLAN.md, check the vendor's own page during onboarding, record what you found with the URL, and keep the Policy Review flag until confirmed. Never present an unverified figure as fact.

## 3. How to work
- **Follow the phase order** in PLAN.md Section 7. Work on one phase at a time. A phase is done only when every acceptance criterion passes and you have shown the evidence (test output, measured numbers).
- **Read before you change.** Inspect existing code and reuse it. DriftPilot (`Self-Maintaining-API-Drift/src/driftpilot/`) is reference material, not a dependency by default: reuse ideas such as byte-exact spans, file hashes, and "report unresolved, never drop" from `usage.py`; reuse the LLM client pattern from `fixers/groq.py`/`llm.py` and the secret-handling pattern from `credentials.py`. Check its licensing and the team's decision on reuse before copying code.
- **Match local style.** Follow the surrounding code's naming, comment density and idiom. Python 3.11+, type hints, Pydantic models for every external boundary, async I/O in the proxy.
- **Small, verifiable steps.** Prefer a working vertical slice over broad scaffolding. Run the tests you wrote. If you cannot run something here (no Docker, no keys, no internet), say so plainly and make only the changes you can verify by reading.
- **Do not widen scope.** Stretch goals (PLAN.md Section 10) wait until the phase gates pass. Do not add payment vendors, new vendors or new languages unprompted.
- **Ask when blocked on a fact only the team has**: API keys, the real vendor terms decision, the LLM key, hosting choices. Otherwise pick the recommended option from PLAN.md, state the choice in your final message, and continue.
- **Commits and pushes only when asked.** Never commit `.env`, keys, certificates' private keys, the vault database, or scanner fixtures containing real-looking secrets (use obviously fake placeholders in fixtures, and keep vault-fingerprint tests on generated keys).

## 4. Definition of done (every change)
- Unit tests for new logic; table-driven tests for the policy engine and validator; contract tests for vendor adapters; scanner changes tested against the labeled corpus with precision and recall reported.
- `ruff`/type checks and the full test suite pass.
- No raw secret appears in logs, errors, API responses, console, exports or test output (add or run the redaction test).
- Documentation updated in PLAN.md if behavior, schema, endpoints or acceptance criteria changed.
- Your final message states what changed, what was verified and how, what could not be verified, and any choice you made that the team may want to redirect.

## 5. Component guide

| Area | Where | Key rules |
| :--- | :--- | :--- |
| Proxy | `backend/app/proxy/` | Pure `decide()`; policies from `POLICIES[vendor]`; refresh on `policy_updated:{slug}`; `on_proxy_error` and `on_cert_error` honored; cache key = method, path, query, body hash, scoped per team |
| Compiler | `backend/app/compiler/` | Output is a draft with clause citations and confidence; validator gates activation; fetch contract URLs HTTPS-only |
| Review workflow | compiler + API + console | States `draft`→`in_review`→`approved`→`active` or `rejected`/`changes_requested`; low-confidence fields and validator errors block approval; four-eyes optional |
| Scanner | `backend/app/scanner/` | Language-neutral IR; vendor catalog is data; three confidence levels; unresolved cases are findings; SARIF output; redacted evidence |
| Vault | `db/`, keys API | Fernet for vendor keys, master key from environment or secret manager, HMAC for virtual keys and fingerprints |
| Console | `frontend/` | Roles enforced by the API; no secrets in UI; live feed from Redis streams |
| Reference app | `apps/tabletonight/` | Every vendor call goes through `gate.lg.localhost` with the service's virtual key and mTLS client certificate; no vendor keys in app repos |
| Developer CLI | `cli/` | `lg login`, `lg init`, `lg dev`, `lg scan`, `lg policy diff`; sandbox keys only |

## 6. Vendors in the reference application
Ticketmaster, Geoapify, Calendarific, OpenWeather, Open-Meteo (failover), OpenRouteService, Frankfurter, Resend (critical, `defer`), Groq (token meter, PII filter). Free limits, terms and verification status are in PLAN.md Section 6.2; re-check each on the vendor's page during onboarding. Quotas are small: use **internal allowances** below the real quota for threshold tests, and never run load that could exhaust a real free quota.

## 7. Environment notes
- Primary development machine is Windows with Docker Desktop/WSL2; use PowerShell-compatible commands in docs or provide both shells.
- Local hostnames: `app.lg.localhost`, `gate.lg.localhost`, `console.lg.localhost`, with certificates from a local CA trusted by the machine. A public CA is not used.
- Vendor calls need internet access from the machine.

## 8. Language and tone in docs, UI and comments
Plain, specific, measurable. State targets with how they are measured. Say what is not covered. No marketing superlatives.
