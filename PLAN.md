# LicenseGate: Active External API Governance & License Control Plane

**Status:** consolidated plan (supersedes `docs/archive/local/licensegate_project_plan.md`, which is kept only as local history).
**Audience:** the build team and any coding agent. Agent working rules live in [AGENTS.md](AGENTS.md).

## Contents
1. [Problem and goals](#1-problem-and-goals)
2. [Solution overview](#2-solution-overview)
3. [Architecture](#3-architecture)
4. [Policy specification](#4-policy-specification)
5. [Tech stack and repository layout](#5-tech-stack-and-repository-layout)
6. [Reference application (the demo system)](#6-reference-application-the-demo-system)
7. [Build plan](#7-build-plan)
8. [Demo scripts](#8-demo-scripts)
9. [Scope and limits](#9-scope-and-limits)
10. [Innovations, stretch goals and open decisions](#10-innovations-stretch-goals-and-open-decisions)
11. [Appendix: vendor research sources](#11-appendix-vendor-research-sources)

---

## 1. Problem and goals

Organizations use many external APIs across teams. Most treat this as an observability problem, so a dashboard only reports *after* billing that a retry loop caused an overage or that a service broke a vendor's terms. LicenseGate turns the contract into enforced runtime and code-level guardrails.

### The three-way disconnect

| Stakeholder | Owns | Blind spot |
| :--- | :--- | :--- |
| **Legal and procurement** | Contracts, pricing tiers, ToS clauses, renewal dates, data-use limits (cache TTL, no AI training, commercial vs dev tiers) | No visibility into how code or live traffic uses the API |
| **Engineering** | Services, scripts, jobs, AI agents, API keys | Shares production keys across `dev`/`staging`, caches restricted data too long, misses deprecation notices |
| **FinOps and operations** | Vendor invoices, budgets | One aggregate bill weeks late, no attribution to team or service, no live brake |

### Failure modes a passive dashboard cannot solve
1. **Silent behavioral breaches:** vendors restrict *how* data is handled (cache limits, no commercial use on free tiers, no forwarding to LLMs).
2. **Key sprawl and shadow usage:** shared keys in notebooks, staging and config files create unattributed spend and security risk.
3. **Cliff pricing and 429 outages:** crossing a quota triggers overage or sudden refusals with no fallback.
4. **Renewal and deprecation cliffs:** expiring licenses and `Deprecation`/`Sunset` headers break production.

### Goals
- Enforce license terms at runtime and in code, per vendor, not with one universal rule.
- Attribute every call to team, service and environment.
- Keep a human decision between LLM-extracted contract terms and live enforcement.
- Prove the system on a real application using real vendor APIs and real data.

---

## 2. Solution overview

**LicenseGate** translates vendor contracts into versioned, vendor-specific policies, enforces them in an egress proxy, audits code and runtime for violations, and forecasts spend. It reduces overage risk and recommends savings; it hard-blocks only where a contract has a hard cap or an operator chose that.

### Four pillars

1. **License-as-Code compiler.** An admin supplies a vendor license, ToS URL or pricing page. An LLM drafts a vendor-specific `license.yaml` with `legal_invariants` (hard ceilings) and ordered `enforcement_rules`. A validator rejects rules that contradict the invariants. **A human approves, edits, rejects or requests changes** in the Policy Review panel before anything goes live. The LLM runs only offline.
2. **Drop-in egress proxy.** Services hold scoped **virtual keys**, never vendor keys, and call `/proxy/{vendor}/{path}`. The proxy injects the real key from an encrypted vault and applies that vendor's policy (meters, caching, throttling, failover, limit behavior). Both network legs are TLS-only.
3. **Static and runtime compliance auditing.** A production-grade **Vendor API Scanner** finds proxy bypass, credentials (including in config files), data-handling and TLS violations. A runtime sniffer tracks `Deprecation`/`Sunset`/rate-limit headers and certificate expiry. Vendor-reported usage is reconciled against proxy-metered usage.
4. **Predictive burn-rate and right-sizing.** Forecasts exhaustion as a date range with confidence, flags underused tiers, and exports an audit-ready **API Bill of Materials (API-BOM)**.

### Design principles
- **Vendor-specific, not fixed.** Each vendor defines its own meter, thresholds, allowed actions and limit behavior. The 80/95/100 pattern is only one example.
- **Deterministic data plane.** Live decisions are pure, testable, replayable code with no LLM.
- **Human in the loop.** LLM output is a draft; only approved versions load.
- **Blocking is a business decision.** Critical vendors (for example a payment or confirmation channel) default to capped overage or deferral, not a hard stop. The operator chooses from the dashboard.
- **Honest claims.** No "zero", "exact" or "guaranteed" unless logically true; targets are measured and reported.

---

## 3. Architecture

### 3.1 Control plane vs data plane

| Plane | Role | Runs | Latency |
| :--- | :--- | :--- | :--- |
| **Control plane** (offline) | LLM reads documents, validator checks rules against invariants, compiles a policy object | On vendor onboarding or policy change | A few seconds, off the request path |
| **Data plane** (live) | Evaluates the compiled policy and Redis meters on every `/proxy/...` call | Every request; deterministic Python, no LLM, no disk or YAML reads | Target p50 under 5 ms added latency, measured |

```mermaid
flowchart LR
    subgraph CP["Control plane (offline)"]
        D["Compiler: LLM + validator"] --> R["Policy Review (human)"]
    end
    subgraph DP["Data plane (live, no LLM)"]
        A["Services (virtual keys, mTLS)"] --> B["Egress proxy"]
        B --> C["Vendor APIs (verified TLS)"]
    end
    R --> E["Policy store: PostgreSQL + Redis"]
    E -- "pub/sub hot-reload" --> B
    C --> F["Audit and forecast: headers, scanner, reconciliation"]
    F --> E
    E --> G["Console (dashboard)"]
```

### 3.2 Runtime request lifecycle
1. A service calls the proxy over TLS/mTLS with `X-LG-Key`.
2. The proxy resolves the virtual key to `(team, service, env, priority)` and fetches the vendor's compiled policy from worker RAM (`POLICIES[vendor]`).
3. **Always-on guards:** allowed environment, endpoint overrides (for example a path that is never cacheable), `allow_ai_forwarding`, PII filter, requests-per-minute ceiling, attribution header.
4. **Meters and rules:** read the vendor's meter (requests, burst window, spend, tokens, or an internal allowance) from Redis and evaluate each trigger. All matching rules apply; the most restrictive action wins (`block` > `shed` > `throttle` > `failover` > `enable_cache` > `alert`). At 100% of the meter, the vendor's `on_limit` mode decides the outcome.
5. **Cache check:** only if enabled by a rule or default **and** allowed by the invariants.
6. **Vault injection and forward:** decrypt the vendor key, inject it, forward over verified TLS with `httpx` (to the failover vendor or a cheaper model when a rule says so).
7. **Telemetry:** read `Deprecation`/`Sunset`/rate-limit headers, update meters (including token cost), write an async `usage_events` row and an audit-chain entry.

### 3.3 Deterministic decision logic
`decide(request_ctx, meter_state, policy) -> Decision` is a pure function. Same inputs always give the same output. The engine code is identical for every vendor; the vendor's approved policy is the only thing that changes behavior. This makes decisions testable with tables, replayable on past traffic, and explainable (each decision logs the rule that fired).

### 3.4 Policy storage and hot-reload
1. **PostgreSQL:** versioned YAML, approval history, audit log.
2. **Redis:** compiled JSON at `policy:{vendor_slug}`.
3. **Worker RAM:** parsed object for O(1) lookup.
On activation the control plane publishes `policy_updated:{vendor_slug}`; every worker refreshes only that vendor, without restart (target convergence about 1 s; a periodic version check re-syncs any worker that missed a message).

### 3.5 Policy Review and approval workflow
The proxy never loads a draft.
- **States:** `draft` → `in_review` → `approved` → `active`; or `rejected` / `changes_requested` (back to a new draft). Edits and re-extractions create new versions; the old active version keeps serving until the new one is activated.
- **Review panel:** each extracted field beside the quoted clause, page and LLM confidence; low-confidence fields block approval until confirmed or edited; validator errors disable Approve; diff against the active version; what-if replay of recent usage.
- **Actions:** **Approve**, **Edit** (form or YAML, re-validated on each edit, marked "human-modified"), **Reject** (reason required), **Request changes** (comments), **Re-run extraction** (reviewer hint).
- **Activation mode:** `observe` (log decisions, do not enforce) then `enforce`.
- **Controls:** roles `uploader` / `reviewer` / `admin`; optional four-eyes rule (uploader cannot approve); every decision recorded with who, when, why and version hash in the hash-chained audit log; approved versions are immutable; rollback re-activates an earlier approved version.

### 3.6 Limit behavior (what happens at 100%)
Each vendor has `criticality` (`critical` / `standard` / `optional`) and an operator-selectable `on_limit` mode, changeable from the dashboard:
- `allow_overage` (pay extra up to a cap), `degrade` (shed non-critical traffic, keep critical), `require_approval`, `alert_only`, `defer` (queue and send after the window resets), `block`.
- `block` is the default only for `optional` vendors with a contractual hard cap. Critical vendors default to capped `allow_overage` plus alerts (or `defer` where the vendor rejects without queueing).
- Optional fallback chain (`then`), for example overage to $2,000, then degrade, then block.
- A time-boxed emergency override requires a reason and is audit-logged. The dashboard shows "overage cost so far" against "traffic that would be blocked".

### 3.7 Transport and secrets security (applies to every phase)

| | Vendor ↔ LicenseGate | Application ↔ LicenseGate |
| :--- | :--- | :--- |
| **Carries** | Real vendor key, request and response data | Virtual key, request and response data |
| **Risk** | `http://` URL or `verify=False` leaks the vendor key | Plain HTTP lets anyone sniffing steal a virtual key |
| **Required** | HTTPS only, verification always on, TLS 1.2+, optional certificate pin or custom CA bundle | TLS only; mTLS with a client certificate bound to the service and its virtual key; HSTS on console and API |
| **Enforced by** | Validator (`LG-E105`, `LG-E106`) and a single `httpx` client factory that never disables verification | Deployment config and startup check; plain HTTP only on `localhost` in a flagged dev mode |

Additional rules:
1. A failover target must meet the same TLS rules and terms at least as strict as the primary (`LG-E102`).
2. The compiler fetches contract URLs over HTTPS only, with size and time limits, refusing private and loopback ranges (SSRF guard).
3. PostgreSQL and Redis use TLS outside throwaway dev; the pub/sub channel is not exposed beyond the control network.
4. **Vault:** vendor keys are *encrypted* at rest (they must be reversible to be used). Virtual keys and scanner fingerprints are stored only as *hashes* (HMAC). The master key comes from the environment or a secret manager, never the database, with a documented rotation procedure. Raw keys never appear in logs, errors, `usage_events`, the console or exports.
5. Certificate expiry (`notAfter`) is tracked per vendor and raises a finding 30 days ahead.
   The proxy captures the verified leaf expiry from the existing TLS stream. Background processing stores the latest observation in `vendor_certificates`. Startup and hourly sweeps check stored observations without contacting vendors. LG-W202 opens at 30 days remaining, escalates on expiry and resolves after a newer observation outside the warning window. A vendor without a recorded peer has unknown status. The recorded observation can become stale if traffic stops.
6. `ops.on_cert_error` defaults to `fail_closed`: a failed handshake or pin mismatch never falls back to unverified HTTP.

### 3.8 Reliability and correctness rules
- **Failover needs response adapters.** Vendors return different shapes; each vendor maps to a canonical schema (for example OpenWeather and Open-Meteo to one weather shape). Without this, failover is not seamless.
- **Metering reconciliation.** Proxy counts can drift from the vendor's bill. Compare with `X-RateLimit-*` headers or vendor usage endpoints and raise a finding when they differ by more than a set percentage. Unexplained vendor-side usage raises `SHADOW_USAGE_SUSPECTED`.
- **Proxy failure policy.** `ops.on_proxy_error` is `fail_open` or `fail_closed` per vendor, with a measured latency budget.
- **Cache legality.** Cache key = method, path, query and normalized body hash, scoped per tenant/team. Never cache when `max_cache_ttl_seconds` is 0. Respect upstream `Cache-Control: no-store`. Tag responses `X-LG-Cache: HIT; ttl=…`.
- **Priority shedding.** Virtual keys carry `priority` (`critical` / `standard` / `batch`); shedding removes `dev` and batch traffic before critical `prod` calls.
- **Virtual key lifecycle.** Hash only, show once, support rotation, revocation, expiry and per-key budgets.
- **Internal allowances.** Team or service budgets set below the vendor's real quota let thresholds be exercised without exceeding a real limit.

### 3.9 Vendor API Scanner (static analysis engine)

DriftPilot's `usage.py` is a good safety model (never executes code, byte-exact spans, file hashes, unresolved flows reported) but is Python-only, intra-module and drift-focused. LicenseGate needs its own engine that reuses those ideas.

**Four questions per repository**

| Question | Detects |
| :--- | :--- |
| **Bypass:** who calls a licensed vendor outside LicenseGate? | `requests`/`httpx`/`aiohttp`/`fetch`/`axios` calls whose URL resolves to a vendor host; vendor SDK clients |
| **Credentials:** which real key reaches the call, and where is it defined? | Literals, `os.getenv`, `settings.X`, pydantic/Django settings, `process.env.X`, resolved to values in `.env*`, YAML/JSON/TOML/INI, docker-compose, Dockerfile `ENV`, k8s, Helm, CI files, Terraform |
| **Data handling:** do vendor data flows break invariants? | Cache or store beyond `max_cache_ttl_seconds` (`redis.set(ex=)`, `setex`, `cache.set(timeout=)`, `TTLCache`, DB/file writes); vendor data or PII to LLM SDKs when forbidden; secrets in logs |
| **Transport:** is TLS safe? | `verify=False`, unverified SSL contexts, `http://` vendor URLs |

**Components (`backend/app/scanner/`)**
1. **Discovery:** `.gitignore`-aware walk, skips venv/build/vendored dirs; hardened archive and git-URL intake (path-traversal and size limits); incremental mode from `git diff`; monorepo roots.
2. **Frontends:** Python (`ast`) and JS/TS (tree-sitter) lowered into one language-neutral IR; rules are written once against the IR; Java and Go are later frontends.
3. **Vendor catalog (data):** `vendor_catalog/<vendor>.yaml` with hosts, SDK packages and client classes, auth styles, env-var names and key patterns; drafted by the compiler, approved by a human, shared by proxy and scanner.
4. **Resolver:** project-wide symbol table and call graph (cross-module, classes, methods), constant folding (concatenation, f-strings, `urljoin`, client `base_url`), and a config resolver linking each reference to its value, file and line ("service `checkout` calls maps with `MAPS_KEY` defined in `deploy/prod.env:12`, bypassing LicenseGate").
5. **Taint engine:** sources (vendor responses, credentials, PII) to sinks (cache/store APIs with TTL extraction, LLM SDKs, loggers, non-vendor hosts), with declared sanitizers and bounded depth.
6. **Rules:** `bypass`, `credentials`, `cache_ttl`, `ai_forwarding`, `pii`, `tls`, `secret_logging`, parameterized by the vendor's invariants so every finding cites the clause it enforces.
7. **Vault fingerprints:** salted HMAC fingerprints of real vault keys confirm a real key wherever it appears with no false positives; the raw key is never stored or shown.
8. **Findings and remediation:** stable fingerprint ids, severity × confidence × environment scoring, SARIF 2.1.0, redacted evidence, baselines and expiring audit-logged suppressions, suggested patches (proxy URL, virtual-key variable, clamped TTL) with optional hand-off to DriftPilot fixers to open a PR.

**Confidence levels:** **proven** (constant-folded host or fingerprint match), **probable** (pattern plus data flow), **unresolved** (could not be computed). Unresolved cases become findings of their own ("unverifiable TTL", "dynamic vendor URL"); nothing is silently dropped.

**Delivery:** CLI, pre-commit hook, GitHub Action / GitLab CI template (SARIF, PR annotations, fail on new high-severity), scheduled full scans, `POST /api/audit/scan`; results stored with a triage workflow.

The history reader checks the old and new line counts in each unified diff hunk. An incomplete hunk, excess body lines or an unsupported hunk header causes an input error. A stream cut between complete hunks still requires checking the Git exit status.

**Shadow-usage layers** (each covers what the others cannot see): scanner (code and config) → vault fingerprints → reconciliation of vendor-reported against proxy-metered usage → optional egress allowlist → honeytoken keys → bounded git-history scan for leaked keys. Static analysis cannot see secret-manager fetches at runtime, reflection, runtime-built hosts or laptops; the later layers cover those.

Admins register a generated decoy via `POST /api/honeytokens` (JSON field `token`, prefix `lg_decoy_` followed by 32–64 URL-safe alphanumeric, underscore or hyphen characters). The response identifies the registration by ID. The `honeytokens` table stores ID, HMAC digest, creation time and active status. Revoke with `POST /api/honeytokens/{identifier}/revoke`. Active decoy use records an audit event and a high-severity `HONEYTOKEN_USED` finding. The gateway rejects decoys with the same invalid-key response after revocation.

The reviewed database scanner accepts bounded Git patches via `--history-stdin` (see README). Historical findings carry a commit `revision` in JSON and SARIF and leave the file SHA-256 empty. Known fingerprints and key digests support proven matches, including revoked decoys. Unmatched virtual-key and decoy patterns are probable.

---

## 4. Policy specification

### 4.1 Schema (`license.yaml`)

| Block | Field | Meaning |
| :--- | :--- | :--- |
| top level | `vendor`, `license_id`, `renewal_date`, `base_url` | Identity and upstream address (`https://` only) |
| `billing` | `meter` | `requests`, `burst`, `spend_usd`, `tokens` or `seats` |
| `billing` | `hard_cap` | `true` only for a real contractual cutoff; gates `block` |
| `billing` | `daily_quota` / `monthly_quota` / `burst_limit` / `monthly_budget_usd` | Limit matching the meter; if both quotas are set the daily one drives `quota_pct` |
| `billing` | pricing fields | `overage_per_1k_usd`, `cost_per_burst_usd`, `price_per_1k_tokens` |
| `billing` | `internal_allowance` | Team or service budget below the real quota |
| `limits` | `requests_per_minute` | Sliding-window ceiling, independent of the monthly meter |
| `legal_invariants` | `allowed_environments`, `max_cache_ttl_seconds`, `allow_ai_forwarding`, `pii_allowed`, `redistribution`, `require_attribution_header` | Contract ceilings no rule may exceed |
| `legal_invariants` | `endpoint_overrides` | Stricter per-path exceptions |
| `legal_invariants` | `transport` | `require_https` (always true), `min_tls` (default 1.2), optional `pin_sha256`, `ca_bundle` |
| `guards` | e.g. `pii_filter(mode: redact)` | Always-on checks |
| `enforcement_rules[]` | `when`, `action`, `params` | Trigger over `quota_pct`, `burst_rate_pct`, `spend_usd`, `spend_pct_of_budget`, `forecast_days_to_limit`, `upstream_429_rate`; action from the closed catalog |
| `ops` | `criticality`, `on_proxy_error`, `on_cert_error` | Business criticality and failure behavior |
| `on_limit` | `mode`, `overage_cap_usd`/`_pct`, `then`, `override`, `active_override` | Behavior at 100% (Section 3.6). `override` is the permission (`allowed`, `max_duration_minutes`, default 120, `requires_reason`); `active_override` is the time-boxed override in force (`mode`, `until`, `reason`, `by`), written only by the override endpoint |

**Action catalog (closed):** `alert`, `enable_cache`, `throttle`, `shed`, `failover`, `downgrade_model`, `block`, `require_approval`, `allow_overage`, `defer`.

**Archetype templates** pre-fill a rule list the admin edits: `hard_quota`, `burst_billed`, `pay_as_you_go`, `flat_fee_seats`.

### 4.2 Validator codes
`LG-E101` caching forbidden by invariants · `LG-E102` failover target has weaker terms · `LG-E103` `block` without `hard_cap` · `LG-E104` downgrade target not in the same contract · `LG-E105` non-HTTPS vendor or failover URL · `LG-E106` TLS verification disabled, `min_tls` below 1.2, or `on_cert_error` weakened · `LG-E107` `on_limit: block` without `hard_cap` and without operator acknowledgement · `LG-E108` invalid vendor auth configuration (style unknown, key or header/param name missing) · `LG-W201` unreachable rule · `LG-W202` certificate expires within 30 days · `LG-W203` `block` chosen for a `critical` vendor (shows lost traffic vs overage cost) · `LG-W204` request meter with no quota set · `LG-E100` policy does not match the schema · `LG-E110` rule parameters invalid for the action · `LG-E111` trigger metric has no matching limit in `billing` · `LG-E112` no allowed environments · `LG-E113` `allow_overage` without a cap.

### 4.3 Illustrative policies

**A. Hard monthly cap, short caching, failover (maps-style vendor)**
```yaml
vendor: geo_maps_pro
license_id: lic_maps_2026_pro
renewal_date: "2027-01-15"
base_url: "https://api.geomaps.example.com"
billing: { meter: requests, monthly_quota: 100000, hard_cap: true, overage_per_1k_usd: 8.50 }
limits: { requests_per_minute: 100 }
legal_invariants:
  transport: { require_https: true, min_tls: "1.2" }
  allowed_environments: ["prod", "dev"]      # staging not licensed -> LICENSE_ENV_VIOLATION
  max_cache_ttl_seconds: 60
  allow_ai_forwarding: false
  endpoint_overrides: { "/places/live": { max_cache_ttl_seconds: 0 } }
enforcement_rules:
  - { when: "quota_pct >= 80", action: enable_cache, params: { ttl_seconds: 60 } }
  - { when: "quota_pct >= 95", action: shed,         params: { envs: ["dev"], priorities: ["batch"] } }
  - { when: "quota_pct >= 95", action: failover,     params: { target_vendor: open_geo_backup } }
ops: { criticality: standard }
on_limit: { mode: block, params: { status_code: 403, code: LICENSE_QUOTA_EXCEEDED }, override: { allowed: true, max_duration_minutes: 120, requires_reason: true } }
```

**B. Caching forbidden, burst-billed, critical**
```yaml
vendor: rt_market_feed
billing: { meter: burst, burst_window_seconds: 1, burst_limit: 50, cost_per_burst_usd: 2.00, monthly_budget_usd: 8000, hard_cap: false }
legal_invariants:
  transport: { require_https: true, min_tls: "1.3", pin_sha256: ["<hash>"] }
  allowed_environments: ["prod", "staging"]
  max_cache_ttl_seconds: 0                   # adding enable_cache -> LG-E101
enforcement_rules:
  - { when: "burst_rate_pct >= 70", action: throttle, params: { envs: ["staging"], priorities: ["batch"], rate_per_second: 5 } }
  - { when: "burst_rate_pct >= 90", action: throttle, params: { priorities: ["standard","batch"], rate_per_second: 1 } }
  - { when: "spend_pct_of_budget >= 90", action: alert, params: { channels: ["slack:finops"] } }
ops: { criticality: critical }
on_limit: { mode: allow_overage, overage_cap_usd: 2000, then: [ { mode: degrade, params: { shed_priorities: ["batch"] } } ] }
```

**C. Pay-as-you-go LLM with PII ban**
```yaml
vendor: llm_provider
billing: { meter: spend_usd, pricing: per_token, price_per_1k_tokens: { large-model: 0.015, small-model: 0.002 }, monthly_budget_usd: 1200, hard_cap: false }
legal_invariants: { transport: { require_https: true, min_tls: "1.2" }, pii_allowed: false, allow_training_on_inputs: false }
guards: [ { pii_filter: { mode: redact, types: [email, phone, card, national_id] } } ]
enforcement_rules:
  - { when: "spend_usd >= 500",  action: alert,           params: { channels: ["slack:finops"] } }
  - { when: "spend_usd >= 1000", action: downgrade_model, params: { from: large-model, to: small-model, shed_priorities: ["batch"] } }
ops: { criticality: standard }
on_limit: { mode: require_approval }
```

**D. Hard daily cap, rejects without queueing, critical (email vendor)**
```yaml
vendor: resend
billing: { meter: requests, daily_quota: 100, monthly_quota: 3000, hard_cap: true, internal_allowance: { daily: 20 } }
legal_invariants: { transport: { require_https: true, min_tls: "1.2" }, allowed_environments: ["prod","dev"] }
enforcement_rules:
  - { when: "quota_pct >= 80", action: alert, params: { channels: ["email:platform"] } }
ops: { criticality: critical }
on_limit: { mode: defer, params: { retry_after: window_reset } }     # never drop a confirmation
```

### 4.4 Data model (PostgreSQL)

| Table | Key columns | Purpose |
| :--- | :--- | :--- |
| `vendors` | `id`, `slug`, `base_url`, `encrypted_api_key`, `fallback_vendor_id` | Upstreams and encrypted secrets |
| `licenses` | `id`, `vendor_id`, `version`, `policy_yaml`, `compiled_policy_json`, `archetype`, `status`, `renewal_date`, `created_by`, `approved_by`, `version_hash` | Versioned policies; compiled JSON is what Redis and RAM serve |
| `policy_reviews` | `id`, `license_id`, `reviewer`, `decision`, `reason`, `field_edits`, `low_confidence_confirmed`, `validator_snapshot`, `decided_at` | Immutable record of human decisions |
| `virtual_keys` | `id`, `key_hash`, `prefix`, `team`, `service`, `env`, `priority`, `expires_at`, `budget`, `is_active` | Service identities and attribution |
| `usage_events` | `id`, `timestamp`, `vendor_id`, `virtual_key_id`, `endpoint`, `status_code`, `latency_ms`, `cache_hit`, `failover_used`, `units`, `est_cost_usd`, `rule_applied`, `action_taken`, `prev_hash` | Per-call telemetry, hash-chained |
| `compliance_findings` | `id`, `source` (`runtime`/`scanner`/`reconciliation`), `vendor_id`, `severity`, `rule_id`, `confidence`, `fingerprint`, `file`, `line`, `evidence_redacted`, `clause_ref`, `remediation`, `status`, `suppressed_until`, `first_seen` | Findings with triage workflow |
| `key_fingerprints` | `id`, `vendor_id`, `hmac_fingerprint`, `created_at` | Scanner key matching without storing keys |

### 4.5 Endpoints
- `ANY /proxy/{vendor}/{path}`: core egress proxy.
- **Licenses and review:** `POST /api/licenses/compile`, `GET /api/licenses/drafts`, `GET /api/licenses/{id}/review`, `PATCH /api/licenses/{id}`, `POST /api/licenses/{id}/approve|reject|request-changes|re-extract|activate`.
- **Limit behavior (built in Phase 3, on the active license id):** `POST /api/licenses/{id}/limit-behavior` (mode, caps, `then`, reason; re-validated; applies to the next request), `POST /api/licenses/{id}/override` (mode, minutes, reason), `DELETE /api/licenses/{id}/override`, `POST /api/licenses/{id}/mode` (`observe` or `enforce`).
- **Meters and deferred requests (Phase 3):** `GET /api/meters/{vendor}`, `GET /api/deferred`, `POST /api/deferred/drain`.
- **Keys:** `POST /api/keys`, `POST /api/keys/{id}/rotate`, `POST /api/keys/{id}/revoke`.
- **Analytics and reports:** `GET /api/analytics/usage`, `GET /api/analytics/forecast/{vendor}`, `GET /api/reports/api-bom`.
  - The admin-only API-BOM returns a versioned JSON inventory of registered vendors with hostname, enabled state, configured minimum TLS and pin presence, last observed certificate, active approved policy summary, open finding count and logged requests grouped by team, service and environment. Counts cover attributed usage records retained for the requested vendor, including cache hits, refusals and requests routed to backups. They cannot be used as billed usage. The report omits credentials, URLs with paths, pins, request data and contract text.
  - The admin forecast endpoint requires an active policy. It returns the effective request quota and window, sample count, requests per day, central and bounding days to exhaustion and latest numeric counters. Status is `unsupported`, `insufficient_history`, `reset_first`, `projected` or `exhausted`. The engine consumes the central estimate only for projected or exhausted request quotas. The first daily or monthly request starts observation. Estimates require six requests and 60 elapsed seconds unless already exhausted. Bounds beyond reset are null.
  - Reconciliation compares changes since the first compatible response. A numeric limit must match the contractual daily or monthly request quota and the Unix reset timestamp must be within two seconds of the UTC boundary. `LG_RECONCILIATION_TOLERANCE_PCT` defaults to 10 percent of proxy delta. Higher vendor usage beyond tolerance raises `SHADOW_USAGE_SUSPECTED`, lower usage raises `USAGE_MISMATCH`. Lifecycle header presence raises `UPSTREAM_DEPRECATION` or `UPSTREAM_SUNSET`. See [runtime evidence](docs/evidence/runtime_analytics.md).
- **Audit:** `POST /api/audit/scan` (path, git URL via safe fetch, or archive; `mode: full|incremental`, `baseline`, `format: json|sarif`), `GET /api/audit/findings`, `PATCH /api/audit/findings/{id}`.
  - Admin scans accept a registered alias in `path`. Configure `LG_SCAN_ROOTS` as a JSON map of service names to trusted absolute directories, ZIP paths or pinned public GitHub URLs (`https://github.com/owner/repo#<40-lowercase-hex-commit>`). The default map is empty. Admin authentication is required. Incremental requests supply `changed` as a nonempty list of relative paths. Optional `baseline` contains prior fingerprint strings and affects the report only.
  - Scanner metadata lives in `scanner_details` keyed by compliance finding ID with a unique fingerprint, redacted result, service, last seen and suppression expiry. GET lists scanner findings with optional `service`, `after` ID and `limit` (1–500). PATCH accepts `open`, `acknowledged`, `resolved` or `suppressed` plus a reason code. Only suppression requires a future timezone-aware `suppressed_until`. Expired suppressions read as open. Rediscovery reopens resolved findings. Scans never infer resolution from absence. Triage does not hide results from raw scans or override CLI gates.

---

## 5. Tech stack and repository layout

| Component | Technology | Responsibility |
| :--- | :--- | :--- |
| Proxy and control API | Python 3.11+, FastAPI, `httpx`, Pydantic | Async proxy, key auth, policy validation, header inspection, failover |
| Real-time state | Redis (TLS) | Counters, sliding windows, TTL cache, pub/sub, streams for the live feed |
| Persistent store | PostgreSQL (TLS) | Vault, policies, telemetry, findings, audit chain |
| Edge and transport | Caddy + local CA (Caddy internal PKI, mkcert or step-ca) | TLS for app, proxy and console; mTLS for services; expiry monitoring. A public CA (Let's Encrypt) is the option for hosted deployment |
| Scanner and forecasting | Python `ast`, tree-sitter, NumPy/Statsmodels | Vendor API Scanner; burn-rate forecasts with ranges |
| Console | React, TypeScript, Tailwind, SSE/WebSocket | Review, live feed, keys, findings, certificates, forecasts, API-BOM |
| Reference app | TableTonight (web + eight services) | Real application on real vendor APIs |

```text
licensegate/
├── backend/app/
│   ├── main.py
│   ├── proxy/        router.py, policy_engine.py, policy_cache.py, meters.py, header_sniffer.py
│   ├── compiler/     schema.py, validator.py, extractor.py
│   ├── scanner/      engine.py, discovery.py, ir.py, frontends/, catalog.py, resolver/, taint.py,
│   │                 rules/, fingerprints.py, findings.py, baseline.py, remediation.py, cli.py
│   ├── vendor_catalog/   one YAML per vendor (shared by proxy and scanner)
│   ├── analytics/    forecaster.py, api_bom.py
│   └── db/           models.py, redis_client.py
├── frontend/         React console
├── apps/tabletonight/  web, web-bff, search-service, planner-service, booking-service,
│                       notify-service, concierge-service, analytics-batch, partner-widget, load/ (Playwright)
├── cli/              `lg` developer CLI
├── deploy/           compose, Caddy config, local CA, secrets layout, runbook
├── tests/            unit/, contract/, doubles/ (test-only vendor doubles, never deployed),
│                     fixtures/sample_bad_repo/ (scanner ground truth + clean files)
└── docker-compose.yml  local development stack
```

---

## 6. Reference application (the demo system)

**Goal:** run LicenseGate as a production-style system in front of a real application that uses real vendor APIs and real data. Test doubles exist only in automated tests; a CI check fails if the deploy config references one.

**Decisions:** demo city is **New York City** (NYC event coverage needs verification; location does not matter to the design); everything runs on **one local machine** (Windows, Docker Desktop/WSL2) with no public hosting; **no payment vendor**. Local hosting does not affect real APIs: services call vendors outbound over the internet and no vendor here needs a public address or callback. The machine must be online during the demo.

### 6.1 The application: TableTonight NYC
1. Pick a date: real **events** (Tickets.dev), **restaurants and cafes** (Geoapify Places), and whether it is a **holiday** (Calendarific).
2. Per result: **weather** (OpenWeather, failover Open-Meteo), **travel time** (FreeRoute), **prices in a visitor's currency** (Frankfurter).
3. **Reserve a table** (stored in the app's database, no deposit) and send a **confirmation email** (Resend). Ticket purchase is a link out to the originating marketplace.
4. **AI concierge** (Groq) builds an itinerary; user text passes the PII filter first.
5. Required attributions (marketplace attribution where required, Geoapify/OpenStreetMap, Open-Meteo CC BY, Calendarific) are displayed and covered by a UI test.

### 6.2 Free usage at a glance
Figures come from public sources found during research. Items marked **unverified** are re-checked on the vendor's own page during onboarding and flagged in review. Free-tier terms can change.

| Vendor | Key? | Free allowance | When exceeded | Terms to respect | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Tickets.dev | Yes | Event discovery is free, quota unverified | Review limits | Event metadata and source links only | Terms pending |
| Geoapify | Yes (free) | 3,000 credits/day, 5 req/s | Refused until the daily reset | "Powered by Geoapify" and OpenStreetMap attribution | Limits confirmed; **caching terms unverified** |
| Calendarific | Yes (free) | 500 calls/month; errors count | Refused after quota | Attribution required; single-language names | Confirmed on pricing page |
| OpenWeather | Yes (free) | 60 calls/min, 1,000,000/month; One Call 3.0: 1,000 calls/day free | Free tiers refuse (429); One Call is pay-as-you-go beyond 1,000/day unless you set a lower cap | Attribution per terms | Consistent across sources; confirm One Call version |
| Open-Meteo | No | About 600/min, 5,000/h, 10,000/day reported | 429 | Free tier **non-commercial**; CC BY 4.0 | **Unverified** limits |
| FreeRoute | Yes | PDF and site disagree on daily limits | PDF lists 429 | Walking matrix | Verify account tier |
| Frankfurter | No | No daily or monthly quota | Abuse rate limiting applies, threshold unspecified | Reference exchange rates | [FAQ](https://frankfurter.dev/) and [v1 endpoint](https://frankfurter.dev/v1/) checked for Phase 6 |
| Resend | Yes (free) | 100 emails/day, 3,000/month; each recipient counts | 429 `daily_quota_exceeded`/`monthly_quota_exceeded`; **not queued** | One verified domain on free plan; unverified-domain sending is, as understood, limited to your own address (check docs) | Confirmed on docs |
| Groq | Yes (free) | Sources disagree (about 1,000 to 14,400 requests/day by model, plus minute and token caps); read the console limits page | 429, no charge | Per terms | **Unverified**: use console values |

Consequences: quotas are small, so thresholds are exercised with **internal allowances** below the real quota; Resend and Calendarific have the tightest quotas (the `defer` and long-cache examples); Open-Meteo's non-commercial terms are acceptable for a demo but must be called out.

### 6.3 How each vendor is governed

| Vendor | Used for | Policy archetype |
| :--- | :--- | :--- |
| Tickets.dev | Events | Meter discovery requests and review reuse terms |
| Geoapify | Geocoding, places | Hard daily cap; cache TTL set in review; attribution check |
| Calendarific | Holidays | Small monthly meter; long cache TTL (daily data) if terms allow |
| OpenWeather | Weather | Request meter; One Call as the cost-threshold example |
| Open-Meteo | Weather failover | Real second vendor, response adapter required |
| FreeRoute | Travel time | Request meter pending quota confirmation |
| Frankfurter | Currency | Keyless: metered and attributed only |
| Resend | Confirmation email | `critical`, `defer` on limit, never dropped |
| Groq | Concierge, compiler LLM | Token/spend meter, `downgrade_model`, mandatory PII filter |

### 6.4 Services (each its own container and virtual key per environment)

| Service | Team | Vendors | Priority |
| :--- | :--- | :--- | :--- |
| `web-bff` | product | user-facing calls | critical |
| `search-service` | discovery | Tickets.dev, Geoapify, Calendarific | standard |
| `planner-service` | planning | FreeRoute, OpenWeather, Open-Meteo, Frankfurter | standard |
| `booking-service` | reservations | Geoapify; calls `notify-service` | critical |
| `notify-service` | platform | Resend | critical |
| `concierge-service` | ai | Groq | standard |
| `analytics-batch` | data | Tickets.dev, Geoapify (nightly refresh) | batch |
| `partner-widget` | partnerships | Tickets.dev, Geoapify (embeddable widget) | standard |
| staging stack | all | same vendors, separate dev-class keys | batch |

Several services share Tickets.dev and Geoapify through different virtual keys, so attribution, per-key budgets and priority shedding act on real traffic.

### 6.5 Local production-style deployment
- Docker compose with hostnames `app.lg.localhost`, `gate.lg.localhost`, `console.lg.localhost` (loopback in browsers).
- TLS on a **local CA** whose root is trusted by the machine; the same CA issues service certificates for **mTLS** (each client certificate identifies a service and is bound to its virtual key). The proxy verifies vendors' real public certificates. PostgreSQL and Redis use TLS. The certificates are locally trusted, not publicly issued.
- Vault, backups, structured logs, metrics endpoint, alerts (email or Slack), certificate-expiry checks, short runbook. Vendor calls need internet access.

### 6.6 Where each LicenseGate tool sits in the flow

| Step | Tool |
| :--- | :--- |
| Onboard a vendor from its real ToS/pricing page | Safe URL fetch, LLM compiler, validator |
| Approve the policy | Policy Review panel, `policy_reviews` audit |
| Register the real key | Vault (encrypted), fingerprint for the scanner |
| Issue a key to each service | Virtual-key management, mTLS identity, per-key budget |
| Every runtime call | Proxy over TLS/mTLS, guards, meters, policy engine, cache, failover, `on_limit`, PII filter, header sniffer, certificate tracking |
| Limits reached | Internal allowances, Limit Behavior panel, `defer`, `downgrade_model`, override |
| Before code ships | Vendor API Scanner in pre-commit and CI |
| After deploy | Scheduled scan linking config to services; reconciliation |
| Ongoing | Forecast ranges, renewal brief, hash-chained audit, API-BOM |

### 6.7 Real usage and failures without mocks
- Traffic comes from real people (team, testers) plus scripted Playwright journeys against the live app; vendor responses are always real.
- TLS failures use real public test hosts (`expired.badssl.com`, `self-signed.badssl.com`, `wrong.host.badssl.com`) and an `http://` URL. Real vendor 429s (for example Resend, Calendarific) are handled as they occur.

---

## 7. Build plan

Seven phases. Each phase ends only when its acceptance criteria pass. Phases build on one another; do not skip ahead.

### Phase 1: Egress proxy and encrypted key vault
**Build**
- Compose stack (FastAPI, PostgreSQL, Redis); virtual keys `lg_{env}_{service}_{rand}` (hash only, show once); Fernet-encrypted vendor keys.
- `/proxy/{vendor}/{path}` with `httpx.AsyncClient`, async `usage_events`, hash-chained audit.
- **Transport:** TLS listener (local CA), a single `httpx` client factory that always verifies certificates and honors `min_tls`, `ca_bundle`, `pin_sha256`; key redaction in logs and errors; master key from environment.

**Acceptance**
- A call with a virtual key reaches a real vendor (for example keyless Open-Meteo and keyed Geoapify) and logs attributed usage without exposing the vendor key.
- `expired.badssl.com`, `self-signed.badssl.com`, `wrong.host.badssl.com` and an `http://` URL are rejected (fails closed, finding logged).
- A grep of logs finds no raw keys.

### Phase 2: License-as-Code compiler and review
**Build**
- Pydantic schema (Section 4); `/api/licenses/compile`; extractor with clause citations and confidence; archetype classification and starter rules.
- `validator.py` with the codes in 4.2, including transport rules; HTTPS-only safe fetch with SSRF guard.
- Review workflow (3.5): states, endpoints, low-confidence and validator gating, diff, roles and optional four-eyes, `policy_reviews`, observe-then-enforce activation, what-if replay.

**Acceptance**
- Real vendor documents produce valid, editable policies, and different vendors produce different rule sets.
- A draft cannot activate with validator errors or unconfirmed low-confidence fields; a rejected draft never reaches Redis or the proxy; every decision is in the audit log with who, when and why.

### Phase 3: Active enforcement and smart routing
**Build**
- `meters.py` (request counters, burst windows, spend/token ledger, internal allowances); `policy_engine.py` as the pure `decide(...)`; policy loading from RAM with pub/sub refresh.
- Full action catalog including `defer`, `allow_overage`, the `on_limit` handler with fallback chain and time-boxed override; response adapters; priority shedding; cache rules (3.8).
- Semantics fixed in the build: a failover rule names its target with `params.target_vendor`; a failover is used only when a response adapter is registered and the target vendor is active, otherwise the primary serves and a `FAILOVER_UNAVAILABLE` finding is raised; an internal allowance below the real quota replaces it as the quota the thresholds use; cache hits and refused requests do not count against a meter; `defer` queues the request (body encrypted) in `deferred_requests` and replays it through the same decision after the window resets; `observe` mode forwards everything and records the decision it would have taken as `observed:<action>:<rule>`; shed and throttle rules never apply to `critical` priority keys.

**Acceptance**
- Vendors with different archetypes behave differently under the same load sweep (table-driven tests): cache at 80%, shed and failover at 95%, `on_limit` at 100%, requests-per-minute enforced, forbidden caching never served, critical vendors never blocked by default.
- Switching `block` to `allow_overage` takes effect on the next request.
- In the scripted failover run, `prod` success rate is at least 99.9% (failures reported), and p50 added latency stays under 5 ms on the test machine.

### Phase 4: Scanner, reconciliation and forecasting
**Scanner milestones**

For a local Python repository call `app.scanner.scan.scan_repository(root, service, state)`.
It reads approved active policy hosts and derives domain-separated HMAC fingerprints
from the vault, including disabled vendors so leaked keys remain detectable.
The lower-level `scan(root, service, catalog, secret)` accepts trusted inputs for tests.
The compiler proposes an optional `catalog_sha256` field (64 lowercase hex characters)
for matching bundled `vendor_catalog/<vendor>.yaml` files. Reviewers must confirm
the digest or edit the draft. The scanner checks the approved digest, slug and host
before using SDK classes, host aliases, env names or key prefixes. A mismatch stops
catalog loading. Catalog entries do not modify proxy authentication or routing.
Findings use
repository-relative paths, one-based lines and zero-based UTF-8 byte columns. Config
locations identify the line only. A linked bypass includes the definition and a
`vault_match` flag. Local discovery skips symlinks and reports files over 1 MiB
as unresolved. The current input is a local directory. Archive and remote intake
belong to the later hardening milestone. See [M1 corpus and limits](docs/evidence/scanner_m1.md).

- **M1 Core + Python:** IR, discovery, Python frontend, constant folding, vendor catalog, config resolver (all formats in 3.9), `bypass` and `credentials` rules, vault fingerprints. *Gate:* labeled corpus of at least 150 cases (literals, env vars, settings classes, 8 config formats, SDK clients, cross-module and class-method flows, negatives) with precision ≥ 95%, recall ≥ 90%, and every planted vault key found.
- **M2 Data handling and transport:** taint engine; `cache_ttl`, `ai_forwarding`, `pii`, `secret_logging`, `tls` rules. *Gate:* per-rule precision and recall published in CI; unresolved cases reported, not dropped.
  - The Python frontend emits source and sink facts with a depth bound of 24. The scanner reads approved `legal_invariants` for each vendor. Cache and AI forwarding restrictions follow the response source. PII permissions follow the recipient. A caller can declare fully qualified PII or secret sanitizers in a trusted catalog. The scanned repository cannot declare its own exceptions.
  - Findings include a `clause` field identifying the applicable invariant or security rule. `site` identifies the sink and `definition` the tracked origin when available. An uncertain TTL or TLS setting retains its rule and carries `confidence=unresolved`. A depth cutoff or unknown chat client with tracked data produces an unresolved flow finding. See [M2 measurements and limits](docs/evidence/scanner_m2.md).
- **M3 JS/TS frontend** on the same IR and rules. *Gate:* the same corpus ported with the same thresholds.
  - Local discovery includes JS, JSX, TS, TSX, MJS, CJS, MTS and CTS. Tree-sitter parses the files. Relative imports use only the discovered file map, with up to four analysis passes. The frontend emits the same call and sink records used by Python. See [M3 corpus and limitations](docs/evidence/scanner_m3.md).
- **M4 Delivery:** CLI, pre-commit, CI action, SARIF, baselines, incremental scan, triage API. *Gate:* runs on at least 3 real open-source repositories with a documented false-positive review; one-file incremental scan in seconds; 100k-line repo within a stated time budget.
  - Incremental CLI input is a NUL-delimited list of root-relative paths from Git. The scanner rebuilds the import graph and reports changed sources and transitive importers. Non-source changes and matched configuration credentials trigger a conservative full scan. Local synthetic targets are 60 seconds full and 10 seconds incremental for 100,000 lines. See [timing method](docs/evidence/scanner_m4.md).
  - The local CLI accepts a trusted host list or an external reviewed SQLite database. JSON reports double as baselines. SARIF locations use one-based lines and retain the UTF-8 byte column in properties. The initial gate maps proven findings to high, probable to medium and unresolved to low. Environment weighting is pending. See [scanner usage](README.md#scanner).
- **M5 Remediation and hardening:** suggested patches, DriftPilot PR hand-off, parser fuzzing, archive/URL intake tests. *Gate:* patches apply cleanly and a re-scan shows the finding gone.
  - JSON findings may include a review-only patch with a SHA-256 digest and UTF-8 byte edits. CLI handoff exports these in LicenseGate's own format. A DriftPilot consumer is still required. ZIP limits are 8 MiB compressed, 24 MiB declared total, 1 MiB per member, 3,000 entries and 32 path components. Public GitHub intake uses codeload with no redirects. See README for supported edits and limitations.

**Other work:** header sniffer (`Deprecation`, `Sunset`, rate limits) and certificate-expiry tracking; reconciliation (`SHADOW_USAGE_SUSPECTED`); optional egress allowlist; honeytoken keys; bounded git-history scan; burn-rate forecaster with ranges; API-BOM exporter.

**Acceptance**
- End-to-end test: a key planted only in `deploy/k8s.yaml` and a bypass call reading it via `settings.MAPS_KEY` across two modules yields one linked finding naming service, config file and line, and call site.
- `tests/fixtures/sample_bad_repo/` findings match ground truth with no false positives on clean files.
- On simulated traffic with a known answer, the forecast's central estimate is within ±10% of the true days-to-exhaustion and its stated range contains it.

### Phase 5: Control plane dashboard (console)
**Build:** React console with Overview and forecast ranges; **Policy Review** (queue, citations, confidence flags, validator results, diff, what-if, Approve/Edit/Reject/Request changes/Re-run); **Limit Behavior** panel (mode, criticality, dropdown, overage cap, cost vs blocked traffic, override); live traffic feed over SSE/WebSocket within about 2 s (service, team, env, priority, vendor, endpoint, cache hit/miss, latency, cost, rule applied); per-vendor meters and allowances; **virtual-key management** (issue, rotate, revoke, expiry, budget); **findings triage**; **certificate and TLS status**; reconciliation; audit-chain verification; API-BOM export. Roles `viewer` / `reviewer` / `admin`, sign-in over TLS, session expiry, audit entry for every state change.

**Acceptance**
- Every feed event matches its `usage_events` row; revoking a key stops that service's next call; role checks are enforced by the API, not only hidden in the UI; no raw vendor or virtual key appears anywhere in the console.

### Phase 6: Production reference application and real-vendor onboarding

The optional `shed` parameter `services` accepts a nonempty list of service names. A matching service, environment or priority selects the request. Critical traffic stays exempt. For example, combine `services: ["partner-widget"]` with `priorities: ["batch"]` to preserve other standard traffic. Invalid service lists produce LG-E110.

With TT_CLIENT_CERT_DIR set, TableTonight uses separate TLS clients for search, planning, notifications and concierge. Events and holidays use search-service. Walking times use planner-service. See [local mTLS setup](README.md#mtls-for-services).

For a selected date, search-service requests Calendarific national holidays for the geocoded country. The optional holidays section excludes local observances. Invalid dates return HTTP 422 before vendor calls. See [holiday setup](README.md#optional-holidays). The [API documentation](https://calendarific.com/api-documentation) supports day, month and national filters on the free tier. [Pricing](https://calendarific.com/pricing) lists 500 monthly calls and required attribution.

TableTonight uses the geocoded search location as the walking origin. The planner sends one POST to FreeRoute `/v1/matrix/foot-walking` with up to ten restaurants. Its response must contain an N×N duration matrix. See [route response and setup](README.md#optional-events-and-walking-times).
**Build:** TableTonight (Section 6) and all services (mTLS is enforced by `LG_MTLS_REQUIRED` with `run_gate.py --client-ca`: the certificate common name must equal the key's service); onboard the nine vendors by feeding each real public terms/pricing page to the compiler and approving through Policy Review; register real keys; issue virtual keys per service/environment; mTLS between services and the proxy; internal allowances below real quotas; OpenWeather to Open-Meteo failover with adapter; legacy script with a `.env` key planted for the scanner and reconciliation; Playwright journeys; backups, metrics, alerts, runbook.

**Acceptance**
- All nine vendors answer with real responses; CI fails if the deploy config references any test double.
- Site, proxy and console present local-CA certificates trusted by the machine; a service without a valid client certificate, or with a revoked key, is rejected.
- Attribution is correct per service, team and environment, and per-service totals reconcile with vendor-reported usage within a stated tolerance.
- Geoapify (internal allowance) shows legal caching at 80%, shedding of batch and partner traffic at 95%, and its limit mode at 100% with the operator switching `block` to `allow_overage` live; Resend (critical) is never blocked and defers instead of dropping; Groq downgrades at its threshold; weather fails over through the adapter.
- The planted legacy script is found, linked to its service, and reconciliation shows the unexplained usage.
- p50 and p95 added latency and success rate are measured and reported.

### Phase 7: Developer-time experience
**Scenes (all against the real system):**
1. **Day one:** `lg login`, `lg init` issue a sandbox key (dev environment, small allowance, local TLS); no vendor key on the laptop; `lg dev` runs on real vendor data through the proxy.
2. **While coding:** the optional `licensegate-sandbox` hook or the same `lg scan --format text --sandbox-gate` command in an IDE flags a direct Geoapify call with file and line. Review the edits and repeat with `--apply REVIEW_ID` to apply one supported local Python fix and rescan.
3. **Pull request:** CI posts SARIF annotations, checks cache TTL, AI forwarding and TLS, and blocks the merge on a new bypass; the fixed PR passes.
   The host-only workflow uses TableTonight's nine vendor hosts and the separate geocoder. Missing policy evidence leaves cache and AI findings advisory. New high-severity results fail the job. Merge enforcement requires a required status check on the target branch.
4. **Policy as code:** a PR editing a vendor policy triggers review, posts a what-if replay on real recent usage, activates in observe mode, then enforce.
   The first supported change is a daily internal allowance below an approved request quota. `lg policy diff` replays 24 hours locally. With `--pr` it produces an aggregate packet for the PR job summary. Authenticated `POST /api/licenses/proposals` accepts the packet or its vendor, base_version and daily fields, recomputes usage and submits a child version for human review. Activation checks the parent digest and requires observe mode first. Hosted CI has no authority to approve or activate.
5. **New vendor in a day:** catalog entry, compiler draft, review, virtual key.
   The selected second geocoder is Open-Meteo Geocoding, slug `open-meteo-geocoding`. Its [search endpoint](https://open-meteo.com/en/docs/geocoding-api) uses a separate host and no vendor credential for free access. Preserve the existing weather policy and Geoapify discovery flow. Review [non-commercial terms](https://open-meteo.com/en/terms), [limits](https://open-meteo.com/en/pricing) and GeoNames attribution. Separate slugs do not establish independent quota entitlements.
6. **Deprecation:** a real `Deprecation`/`Sunset` header raises a finding and hands off to DriftPilot for a fix PR.
   New direct lifecycle findings reference the first usage event. The local hand-off exports a probe-disabled DriftPilot scan index of literal TableTonight gate calls. Older events matched by vendor and time are candidates for review. Automated lifecycle fixes and PR creation are still pending.
   TableTonight requests [Frankfurter v2 rates](https://frankfurter.dev/) with USD base, a single quote and the ECB provider. Validate the returned pair, date and positive rate before adapting the row to the existing currency response.
7. **Cost awareness (stretch):** PR comment estimates quota impact of new call sites.
   Compare TableTonight Python `gate.call` sites against the base branch. Model 100 daily executions per site and a 30-day month against the base policy snapshot. Report changes in request counts and quota percentages. A read-only scan writes the summary. A separate job may update a same-repository PR comment. See README for assumptions and limits.

**Acceptance:** each scene runs end to end within its scripted time budget; the PR gate fails on a seeded bypass and passes after the patch; a sandbox key cannot consume the production allowance; scanner runtime on the TableTonight repositories is under a stated limit.
Use a local target of under 1 second per in-process host-mode scan of `apps/tabletonight` over five runs. Measure scanner time separately from Python startup and CI setup.

---

## 8. Demo scripts

### Show the proxy and virtual keys first

In **Proxy flow**, select **Focus API** to hold one vendor on screen. Each branch pairs a virtual key with its observed team, service and environment. Read from API to teams to explain sharing. Replay moves from the caller toward the API. Use Frankfurter for a real example when multiple keys appear in the recent window, or choose the labeled venue demo. One key can appear under several APIs.

1. Sign in as reviewer or admin. Open **Proxy flow** beside TableTonight. Expand **TableTonight service and key assignments**. The app receives service credentials at setup. Vendor secrets remain in LicenseGate. A virtual key identifies a caller and does not split or copy a vendor secret.
2. Run one dated NYC plan in TableTonight. Watch the recorded requests arrive. Use the service and key selector to isolate search or planner traffic. Compare the Geoapify calls with events and holidays using separate keys. A planner key can serve both weather and currency. Run a currency conversion to show that reuse.
3. Select a service key or API in the graph to hold its latest matching request. Compare its ID in **Manage virtual keys**. The eight-character display fingerprint is derived from the stored key hash. Use **Older**, **Newer** and **Replay path** to inspect recorded traffic locally. Only a recorded forwarded outcome animates past the proxy. Use **Follow latest** to resume. Keep real application keys intact during the walkthrough.
4. Explain that the chart groups the last 200 recorded proxy events by requested vendor after filtering. Cache hits and refusals count as requests. This is neither a count of upstream calls nor a list of access permissions. The console polls every second. The feed includes numeric key IDs for reviewers and admins only. A missing ID means the request could not be attributed to a key.

### Demo execution policy

Updated to reflect the user's demo instructions. Keep every configured real
vendor available throughout the demonstration. Use Tickets.dev, Geoapify,
Calendarific, OpenWeather, Open-Meteo, FreeRoute, Frankfurter, Resend and Groq
in their implemented roles, plus the approved Open-Meteo Geocoding addition.
The prior Ticketmaster and OpenRouteService replacements remain in effect.
Do not disable a real provider, revoke an application key, lower a real
allowance, exhaust a free quota or change a real policy to stage a failure.
Existing approved policies continue to apply. This instruction does not
remove contractual limits or transport enforcement.

Use an additional isolated demonstration vendor for quota spikes, cache
thresholds, shedding, throttling, blocking, capped overage, deferral, model
downgrade, simulated failover and reconciliation discrepancies. Use a separate
temporary database, keys and meters. Current implementation permits test
doubles only inside automated tests, so run these demonstrations through the
existing tests under tests/ and label the results simulated. A standalone
mock service would require a separate implementation change and is deferred.
Test doubles must never replace the real vendors in the running application.

*User-approved demo carve-out (2026-12-19):* TableTonight includes an optional
**Peak Night Sweep (Deep Venue Search)** panel forwarding to `TT_PEAK_SWEEP_URL`
(unset by default, returning `not_configured`). When started explicitly for a
demo (`python -m tests.doubles.peak_rush` on `127.0.0.1:8899`), that separate
service runs LicenseGate's real proxy and `decide()` engine inside a throwaway
SQLite database backed by `EchoVendor` to demonstrate 80% cache+alert, 95%
service shedding, and 100% live `on_limit` switches without touching any real
vendor, key, or quota. `apps/tabletonight/` never imports or references
`tests/doubles/`.

Proceed in this order.

1. Check application and console health, configured vendor availability and
   current approved policy states. Record gaps without changing real policies.
2. Show the real TableTonight journey, holidays, walking routes, currency and
   concierge. Show Open-Meteo and the added geocoder with small real requests
   when their normal application paths do not call them. Record vendor usage.
3. Demonstrate reservations and Resend using the isolated test, as requested
   by the user. Live email is omitted. Keep real Resend configured and available.
4. Show team and service attribution, review controls, validator errors and
   lifecycle decisions. Use additional test identities and isolated state for
   revocation, rejected drafts and invalid policy examples.
5. Run isolated threshold and failure scenarios with clear simulated labels.
   Keep every real application vendor available while these tests run.
6. Show real certificate status, audit-chain checks, scanner findings, forecast
   and API-BOM. Use isolated tests for deliberately invalid TLS configurations.
7. Present the existing developer workflow and hosted PR evidence. Record
   implemented behavior, observed results, timings and outstanding limitations
   separately. Keep deferred acceptance gaps visible.

This execution policy governs the demonstrations below wherever a scripted
step would otherwise restrict a real vendor or send a live email.

### Why LicenseGate beats a simple dashboard

| Dimension | Traditional dashboard | LicenseGate |
| :--- | :--- | :--- |
| Role | Reports after spend happens | Enforces before breaches occur |
| License handling | Static notes and reminders | Executable policy compiled from contracts, human-approved |
| Quota spikes | Email after overage starts | Each vendor's own behavior: legal caching and failover, throttling where caching is forbidden, cost-based model downgrade, deferral for critical vendors |
| Code compliance | Blind to how responses are used | Scanner finds bypass, keys in config, illegal caching and LLM forwarding, with measured precision and recall |
| Attribution | Vendor-level totals | Per team, service and environment for all proxied traffic |

### Part A: TableTonight in production (about 12 minutes)
Runs locally on the full stack with real vendors and real New York City data. The console is open beside the app. No mock vendors.
1. **Real user journey (2 min):** pick a date; real events, restaurants, holiday status, weather, travel time and visitor-currency prices appear; reserve a table; the confirmation email arrives; the concierge writes an itinerary. Each call appears in the console within about 2 s with service, team, environment, vendor, cache hit or miss, latency and cost.
2. **One vendor, many services (1.5 min):** Geoapify is used by four services through four virtual keys; show attribution and budgets; **revoke** the partner widget's key and show its next call rejected.
3. **Policy from real documents (2 min):** open a draft built from a vendor's real terms page: clause citations, a low-confidence field, validator results, diff. **Edit**, **approve**; **reject** a second draft and show it never goes live; try caching on a no-cache vendor and see the validator refuse it.
4. **Each vendor reacts differently (3 min):** with internal allowances, push Geoapify through 80% (legal caching), 95% (batch and partner traffic shed) and 100%; switch `block` to capped `allow_overage` in the Limit Behavior panel and watch traffic continue with cost tracked. Show Resend never blocked and deferring, Groq downgrading its model, and weather failing over from OpenWeather to Open-Meteo.
5. **Security (1.5 min):** local-CA certificate chain trusted by the browser, mTLS service identities, a call without a client certificate refused, a vault view with fingerprints and no raw key. Register `expired.badssl.com`, `self-signed.badssl.com` and an `http://` URL as vendors and show each rejected; verify the audit chain.
6. **Compliance (2 min):** scan the TableTonight repositories: a legacy script calling a vendor directly with a key in `.env` is found and linked to its service with a suggested patch; reconciliation shows vendor-reported usage above proxy-metered usage. Finish with the forecast range, renewal brief and **API-BOM** export.

### Part B: development time (about 5 minutes)
1. **Day one:** `lg login`, `lg init`, sandbox key, `lg dev` on real data.
2. **Commit:** pre-commit scanner flags a direct Geoapify call; apply the patch.
3. **Pull request:** CI annotates and blocks the merge on a seeded bypass; the fix passes.
4. **Policy as code:** a policy PR triggers review and a what-if replay, observe mode first.
5. **New vendor:** add a second geocoder through catalog, compiler, review and a new key.
6. **Deprecation:** a `Sunset` header raises a finding and DriftPilot opens a fix PR.

---

## 9. Scope and limits

What LicenseGate does and does not claim:
- **Coverage:** attribution and enforcement apply only to proxied traffic. Bypass is found best-effort by the scanner, reconciliation, the optional egress allowlist and honeytokens.
- **Scanner reach:** frontends cover Python first, then JS/TS. It cannot see reflection, runtime-built hosts, secret-manager fetches or laptops. Findings carry confidence, and precision and recall are measured and published.
- **Forecasts are estimates:** a date range with confidence, not a promised date.
- **Vendor billing may differ** from proxy meters; reconciliation flags gaps.
- **Blocking is the operator's call:** LicenseGate recommends a mode from criticality and contract terms; a person chooses; every change is audit-logged.
- **LLM output is a draft:** a human decides in Policy Review. Review reduces but does not remove the risk of a plausible-but-wrong value, so low-confidence fields block approval and edits are tracked against the LLM original.
- **Targets are measured:** latency and success rates are reported from the demo load, not assumed. Load is modest because free quotas are small; figures come from real users and scripted real journeys.
- **Demo environment:** real vendor APIs and real data only; test doubles exist solely in automated tests. Honest qualifications: one local machine with a locally trusted CA, no payment vendor (no deposits), ticket purchase is a link out to the originating marketplace, and thresholds use internal allowances so real quotas are not exceeded.
- **Vendor terms and limits:** numbers come from public sources and several are unverified (Tickets.dev and Geoapify caching terms, Open-Meteo limits, Groq limits). Each is re-checked on the vendor's page during onboarding. Some free tiers (for example Open-Meteo) are non-commercial.

---

## 10. Innovations, stretch goals and open decisions

### In scope (already in the phases above)
What-if replay and observe mode · operator-selectable limit behavior · clause citations and confidence · taint-style scanning · vault-key fingerprints · reconciliation · hash-chained audit and API-BOM · forecast ranges · DriftPilot hand-off for deprecations and scanner patches · developer CLI and CI gate.

### Stretch
- **LLM-vendor awareness:** per-team and per-agent token budgets; runtime detection that a response from vendor A appears in a prompt to vendor B (response fingerprints matched against outbound LLM bodies).
- **Quota lending:** team allowances with approved borrowing, audit-logged.
- **Renewal negotiation brief:** a one-page report from real usage (p95 month, growth, recommended tier, waste, alternatives).
- **Honeytoken keys** and bounded git-history scan, if not finished in Phase 4.
- **PR cost estimate** for new call sites; Java and Go scanner frontends.

### Open decisions (defaults shown)
- Reuse of DriftPilot code and dashboard patterns (default: reuse as libraries or patterns; keep LicenseGate in its own codebase).
- Console stack (default: React as specified; a lighter UI is acceptable if the judging criteria do not require React).
- Real LLM key for the compiler (default: Groq; confirm free-tier limits on the console).
- Whether a Tickets.dev country test or any added vendor is wanted beyond the nine.

### Risks
Free-quota exhaustion during rehearsals (use internal allowances and daily budgets) · unverified vendor terms · scope of the scanner (milestone gates keep it honest) · LLM extraction mistakes (human review and validator) · local machine downtime during the demo (backup recording and a pre-demo health check).

---

## 11. Appendix: vendor research sources
Retrieved 2026-12. Re-check each during onboarding.
- Tickets.dev [Events documentation](https://tickets.dev/docs)
- Calendarific: [Pricing](https://calendarific.com/pricing), [API documentation](https://calendarific.com/api-documentation)
- Geoapify: [Pricing](https://geoapify.com/pricing), [Pricing details](https://www.geoapify.com/pricing-details) (caching terms still to confirm on Geoapify's own terms page)
- OpenWeather: [Pricing](https://openweathermap.org/price), [Detailed limits](https://openweathermap.org/full-price.md), [FAQ](https://openweathermap.org/faq)
- Open-Meteo: free tier non-commercial, CC BY 4.0; confirm limits on the official site
- FreeRoute [API documentation](https://maps.freeroute.org/docs) and [public site](https://freeroute.org/)
- Resend: [Account quotas and limits](https://resend.com/docs/knowledge-base/account-quotas-and-limits), [Pricing](https://resend.com/pricing)
- Groq: [Rate limits](https://console.groq.com/docs/rate-limits) (secondary sources disagree; use console values)
- Frankfurter: keyless, no hard figures published in research
- Not used: Stripe (no payments in the demo), TheMealDB (shared test key only), food-recipe APIs (conflicting limits)
