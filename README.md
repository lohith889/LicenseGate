# LicenseGate

See [workspace layout](docs/workspace.md) for source folders, local state and archives.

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

### Console

The console is served at `/console/` on the gate once `frontend/dist` exists (`cd frontend; npm install; npm run build`). It needs HTTPS and signs in with a role token from `.env` (`LG_ADMIN_TOKEN`, or `LG_VIEWER_TOKEN` / `LG_REVIEWER_TOKEN` if set). Five failed sign-ins from one address lock sign-in for five minutes. Roles are enforced by the API: viewer (traffic, overview, meters), reviewer (policy review, what-if replay, findings triage, API-BOM), admin (activation, limit behaviour, overrides, virtual keys, audit check). The browser test (`tests/browser`) needs Google Chrome and Playwright and skips when they are missing.

### TableTonight (reference application)

`apps/tabletonight/` calls every vendor through the gate with virtual keys only.

```powershell
.venv\Scripts\python scripts\seed_tabletonight.py --gate-url https://localhost:8443 --ca deploy\ca\root-ca.pem
$env:TT_GATE_URL="https://localhost:8443"; $env:TT_CA_BUNDLE="deploy\ca\root-ca.pem"
# Virtual keys load automatically from .env.tabletonight.
.venv\Scripts\python -m apps.tabletonight.main
```

The seed script registers the vendors and writes the virtual keys once to the gitignored `.env.tabletonight`. Every vendor call is refused until its policy is approved and activated. Tickets.dev and FreeRoute need keys before their sections return data.

### mTLS for services

On an existing local CA, issue missing service identities with the command below.
The original CA creation script regenerates the root, so reserve it for initial setup.
Start the gateway with these settings when restarting the demo.

```powershell
.venv\Scripts\python -m scripts.issue_tabletonight_certs
$env:LG_MTLS_REQUIRED="true"
.venv\Scripts\python scripts/run_gate.py --cert deploy/ca/gate.lg.localhost.pem --key deploy/ca/gate.lg.localhost-key.pem --client-ca deploy/ca/root-ca.pem
```

In the TableTonight shell, set `$env:TT_CLIENT_CERT_DIR="deploy/ca"` alongside
the gate URL and CA bundle above before starting the app. Leave TT_CLIENT_CERT
and TT_CLIENT_KEY unset in this mode. The app uses a separate HTTPS connection
pool for each service. The gateway checks the certificate name against the key.

### Checks

`scripts/check_no_doubles.py` fails if deploy configuration refers to a test double (AGENTS.md rule 5). CI runs it.

FreeRoute #11 and Tickets.dev #12 are active locally in observe mode. A live NYC plan returned ten events, ten restaurants, walking times for all ten and weather. Resend accepted a test email and Frankfurter returned a USD to EUR rate. See [Phase 6 next steps](PROGRESS.md#next-step-phase-6).

### Optional holidays

Set `LG_CALENDARIFIC_API_KEY` in the gateway's gitignored `.env`, rerun the seed
command above and restart TableTonight. The seed script issues `TT_KEY_HOLIDAYS`
for search-service. Review and activate the Calendarific policy before live use.

Use `/api/plan?date=2026-07-04` to request national holidays in the geocoded
country. The result includes `holidays.data.is_national_holiday` and `names`.
Display the returned attribution. An undated plan skips the lookup. A dated
plan without a holiday key returns `not_configured` for this section.

### Optional events and walking times

Set `LG_TICKETDEV_EVENTS_API_KEY` and/or `LG_FREEROUTE_API_KEY` in the gateway's
gitignored `.env` and rerun the seed command above. Existing registrations
are skipped, so this does not rotate credentials. The script issues
`TT_KEY_EVENTS` for search-service and `TT_KEY_ROUTE` for planner-service
when the corresponding credential and registration exist. Tickets.dev uses
`https://api.tickets.dev`, the `x-api-key` header and
`GET /v1/events?query=<city>&pageSize=10`. It returns catalog event records with
marketplace source links. Add a date to filter with `from` and `to`.
FreeRoute uses
`https://api.maps.freeroute.org`, the `X-API-Key` header, and
`POST /v1/matrix/foot-walking`. Reload the
generated environment and restart TableTonight. Review the active policy
for each slug (`tickets-dev`, `freeroute`) before use. FreeRoute matrix
responses must be square. The app reads durations from the origin row and
returns null for unreachable routes.

For a configured route, `/api/plan` sends one [walking matrix](https://maps.freeroute.org/docs)
through the gate from the geocoded location to up to ten restaurants.
`route.data.walking_seconds` follows restaurant order. A missing coordinate
or unreachable destination gives a null entry. No usable destinations
gives `not_requested`. A missing route key gives `not_configured`.

## PR quota estimates

Compare two trusted local checkout paths from an installed LicenseGate environment.
The script reads candidate files as data. Run the script from the trusted base.

```powershell
.venv\Scripts\python -I scripts/quota_impact.py ..\base ..\candidate --runs-per-day 100
```

The LicenseGate PR job compares Python `gate.call` sites in `apps/tabletonight`
by file, vendor, HTTP method and path. It counts duplicate sites and ignores
line shifts. A replacement within one vendor counts as an addition and a
removal. The default scenario assumes each site sends one request per
execution, 100 times per day, for 30 days. One extra Geoapify site would
use 100/3,000 or 3.33% of the modeled daily allowance.

`scripts/request_quotas.json` records the approved request limits and policy
versions checked on 2026-12-18. Refresh it in a reviewed base-branch change
when policies change. CI never reads the local policy database. Unknown
limits stay unknown. A missing vendor literal is grouped under unknown.
Syntax or read failures on detected Python files withhold the estimate.
The estimate excludes other callers, indirect wrappers, actual traffic,
retries, cache hits, credit weights, shared quotas and dollar pricing.

Once the estimator is on the base branch, every PR gets a job summary.
Same-repository PRs can also get one updated comment for a change or
incomplete scan. The comment job has PR write permission and checks out
no code. Fork and Dependabot runs use the summary only.

## Deprecation review

New runtime `UPSTREAM_DEPRECATION` and `UPSTREAM_SUNSET` findings include
the initial usage event ID when the vendor matches. Existing open findings
remain deduplicated by vendor and rule. For a legacy finding, verify the
candidate request independently. A timestamp match alone cannot establish
which response carried the header.

From the repository root, use the finding and usage IDs from your database.
The example uses the local Frankfurter record. Use a fresh output directory
for each scan.

```powershell
.venv\Scripts\python scripts/lifecycle_handoff.py --finding 1 --usage 19 --out .driftpilot/review-1
driftpilot scan --config .driftpilot/review-1/driftpilot.yaml
```

The exporter reads SQLite in read-only mode and parses
`apps/tabletonight/app.py` without importing it. It matches literal
`gate.call` vendor, path and method arguments. The generated index maps
those calls to HTTP request syntax at their original line numbers.
Dynamic calls and other services need separate review. Only use the index
for offline scans. Never execute it or apply fixes to it. Review the actual
consumer, check the vendor documentation, test the change and rescan.
DriftPilot 0.1.0 has no lifecycle change type. The scan does not open a PR.

## Second geocoder onboarding

Open-Meteo Geocoding is a separate onboarding exercise. TableTonight still
uses Geoapify for discovery. The [free geocoding API](https://open-meteo.com/en/docs/geocoding-api)
requires no vendor key. The application still needs a LicenseGate virtual key.

For a new installation, compile the terms once from the project root.
Check the Policies queue first to avoid creating duplicate drafts.

```powershell
.venv\Scripts\python scripts/compile_doc.py --slug open-meteo-geocoding --criticality optional --base-url https://geocoding-api.open-meteo.com --url https://open-meteo.com/en/terms
```

In Policies, compare the pinned catalog digest with the SHA-256 of
`backend/app/vendor_catalog/open-meteo-geocoding.yaml`. Check the intended
use against the [non-commercial terms](https://open-meteo.com/en/terms)
and [free pricing tier](https://open-meteo.com/en/pricing). The terms specify
fewer than 600 calls per minute, 5,000 per hour and 10,000 per day.
Pricing also lists 300,000 per month. These figures do not establish
how the provider enforces each window. Review the compiler's hard-cap
assumption and the operator's limit action separately. Account for weather
traffic when budgeting. Separate policies do not coordinate these meters.
Credit Open-Meteo and GeoNames when displaying location data.

After human approval, activate in observe mode and register the following
body through the authenticated `POST /api/vendors` endpoint.

```json
{"slug":"open-meteo-geocoding","base_url":"https://geocoding-api.open-meteo.com","auth_style":"none"}
```

Issue a new service virtual key for an approved environment. For a permitted
dev environment use `lg init --team discovery --service search-service` in
a separate working directory to preserve the existing sandbox key. Verify one
`GET /proxy/open-meteo-geocoding/v1/search?name=London&count=1` through the
HTTPS gate and check the usage event. Keys are service credentials and
are not restricted to this vendor.

## Policy proposals

Use a trusted local installation to preview a daily internal request allowance.
The example targets Geoapify v4 and uses a deliberately small test allowance.
Choose the current active version and a positive integer below its daily quota.
Run from the trusted project directory with a local SQLite database.

```powershell
lg policy diff docs/examples/geoapify-proposal.json --db licensegate.db
```

The command opens SQLite read-only and replays up to 20,000 recorded requests
from the previous 24 hours. It reports truncation and compares simulated
refusals with actual outcomes. It does not simulate cache hits, failover,
model downgrade or upstream 429 history. It makes no vendor requests.

To prepare a PR, review the counts for disclosure first. The packet includes
the vendor, version, proposed allowance and aggregate traffic counts. Only
share it in a repository authorized to receive those counts.

```powershell
New-Item -ItemType Directory -Force policies | Out-Null
$packet = lg policy diff docs/examples/geoapify-proposal.json --db licensegate.db --pr
if ($LASTEXITCODE -eq 0) { $packet | Set-Content policies/geoapify.json -Encoding ascii }
```

The Policy review workflow displays changed `policies/<vendor>.json` packets
in the Actions job summary. It needs the summary script and package on the
base branch. It rejects empty replay samples. Counts are author-supplied.
The hosted runner has no access to the local database.

A reviewer submits the packet or the original three-field proposal to
`POST /api/licenses/proposals` through the authenticated local HTTPS API.
The API recomputes the replay and creates an in-review version. In Policies,
check the diff, confirm the allowance, resolve warnings and approve. Activate
in observe mode, inspect traffic, then switch to enforce explicitly. A changed
or replaced parent policy prevents activation. Merging or deleting a file
does not change live policy.

## Scanner

After installing the editable package, run from the project root in PowerShell.

```powershell
.venv\Scripts\lg.exe scan tests/fixtures/sample_bad_repo --service checkout --host geoapify=api.geoapify.com --format sarif --fail-on-new-high
```

This fixture triggers one bypass at service.py line 7 and exits 1. Without
`--fail-on-new-high` a successful scan exits 0. Input and configuration
errors exit 2. Reports go to stdout. Repeat `--host vendor=hostname` for
additional trusted hosts. Host mode does not load policies, SDK mappings
or vault fingerprints. Missing policy constraints may yield unresolved findings.

For approved policy and vault checks replace the host options with
`--reviewed-db <path-to-trusted-licensegate.db>` outside the scanned tree.
The CLI opens SQLite read-only and requires LG_MASTER_KEY and LG_KEY_HMAC_SECRET
in the process environment. It does not load a dotenv file for these settings.
Keep these credentials out of pull request jobs.

Use the default JSON format to save a trusted baseline outside the scan root
as UTF-8. Pass `--baseline <prior-report.json>` with the same service and
scope. Existing results remain visible. A changed source location, rule,
vendor, confidence, clause or linked definition can count as new. Replacing
code at the same location with a similar violation can retain the old ID.

### Bounded credential history

Run from a trusted checkout in Git Bash with the reviewed database and
environment above. Use a database initialized with the current schema.
Pipe patches directly to the scanner since they may contain secrets.

```bash
set -o pipefail
git --no-pager -c core.quotePath=false log -n 50 --no-color --format=%H --no-ext-diff --no-textconv --no-renames --src-prefix=a/ --dst-prefix=b/ -p -U0 -- |
  lg scan . --service web --reviewed-db /trusted/path/lg.db --history-stdin --fail-on-new-high
```

Check the pipeline exit status before relying on the report. Incomplete
diff hunks cause an input error. A download or Git failure between complete
hunks can still leave a valid partial stream. This scans
added text in the supplied patches only. It can miss binary content, merge
changes, encoded credentials and older commits. Candidates are runs of at
least eight ASCII letters, digits, underscores, dots or hyphens. The scanner
rejects input exceeding 100 commits, 8 MiB, 64 KiB per line or 1,000 findings.

### Pull request checks

The LicenseGate PR workflow installs the CLI and annotation helper from the
base revision. Both must already be reviewed and available there before the
first PR check can succeed. It compares full host-mode scans of the base and
proposed merge, emits annotations for new findings, uploads SARIF and fails
on new high-severity results. No vault secrets are required. Host mode cannot
enforce vendor-specific cache or AI constraints without approved policies.
Cache TTL and AI forwarding findings without policy evidence appear as
unresolved notices. A proven TLS violation or direct vendor bypass fails
the check when new. The host list covers TableTonight's nine vendor mappings
and the second geocoder. Annotations use repository-relative paths.

Run `python -m pytest -q tests/unit/test_scene3.py` to exercise the baseline,
new bypass, flow checks and corrected call locally. To enforce the result
on GitHub, require the `scan` job from LicenseGate PR in the target branch's
rules and verify it on a hosted PR. The updated annotation helper takes
effect once it is on the trusted base branch.

### Local scanner API

Register only trusted local checkouts on the backend. For example, add
`LG_SCAN_ROOTS='{"checkout":"D:/projects/checkout"}'` to the backend environment
and restart it. The default configuration enables no directories.

Use the admin bearer token over TLS. Send `{"path":"checkout"}` to
`POST /api/audit/scan`. For a partial scan add `"mode":"incremental"` and
`"changed":["src/client.py"]`. Use `GET /api/audit/findings?service=checkout`
to find the stored ID. Send `{"status":"acknowledged","reason":"investigating"}`
to `PATCH /api/audit/findings/{id}`. Other reasons include `false_positive`,
`accepted_risk`, `fixed` and `recheck`. Suppression also requires a future
`suppressed_until` timestamp with a timezone. Triage affects the stored view.
Reports still show suppressed findings.

### ZIP, GitHub and review exports

Use a local ZIP path with `--zip`, or a public GitHub HTTPS repository URL
with `--revision` and a full lowercase commit SHA. For example, in PowerShell:

```powershell
.venv\Scripts\lg.exe scan https://github.com/encode/httpcore --revision 10a658221deb38a4c5b16db55ab554b0bf731707 --service review --host groq=api.groq.com
```

Archives are parsed in memory. Archive paths retain the top-level folder.
Archive scans include ignored files and skip build and dependency directories.
The API accepts registered aliases for ZIP paths and pinned GitHub snapshots.
It does not accept arbitrary uploads or request-supplied remote URLs.

JSON reports include optional patch suggestions. Use `--format handoff` for
a review packet containing only suggested edits, their fingerprints and file
identifiers. This is a LicenseGate format with no live DriftPilot integration.
Confirm each original SHA-256, review byte offsets, apply a single suggestion
and rescan before further edits. Scans are read-only unless you pass `--apply`.
The scanner does not open PRs.

For sandbox development, run this from the project root as an IDE task or
configure the `licensegate-sandbox` hook with the same service and host arguments.

```powershell
lg scan . --service search --host geoapify=api.geoapify.com --format text --sandbox-gate https://localhost:8443 --fail-on-new-high
```

Review the file, line and proposed edits. Repeat the command with `--apply REVIEW_ID`
using the printed ID to apply one local Python fix and rescan. Changed files
require a fresh review. The sandbox fix uses the virtual key from `lg dev`,
disables redirects and uses `LG_CA_BUNDLE` or the Requests trust store.

The default Python proxy suggestion outside sandbox mode requires an existing os import and a
simple requests.get call without authentication or query parameters. It assumes
the gate CA is trusted by requests and that LG_VIRTUAL_KEY, LG_CLIENT_CERT
and LG_CLIENT_KEY are provisioned. Verify the vendor base path before use.
TTL edits cover positive policy ceilings and literal ex or timeout keywords.
Forbidden caching requires a manual redesign. JS and TS edits remain manual.

The optional pre-commit hook `licensegate-scan` takes arguments such as
`[--service, checkout, --host, geoapify=api.geoapify.com]`. It runs a full
local scan. It is not installed automatically.

### Incremental scans

From the repository root, pass both sides of renames as NUL-delimited paths.
This example scans the checked-out working tree against a trusted main branch.
Use Bash with pipefail so Git errors fail the job.

```bash
set -o pipefail
git diff --no-renames --name-only -z origin/main...HEAD -- | lg scan . --service checkout --host geoapify=api.geoapify.com --diff-stdin --fail-on-new-high
```

In Windows PowerShell, keep the binary path list out of text pipelines. This
example checks Git's exit code before passing its output to the scanner.

```powershell
.venv\Scripts\python -c "import subprocess as sp, sys; diff=sp.check_output(['git','diff','--no-renames','--name-only','-z','origin/main...HEAD','--']); sys.exit(sp.run([sys.executable,'-m','app.scanner.cli','scan','.','--service','checkout','--host','geoapify=api.geoapify.com','--diff-stdin','--fail-on-new-high'],input=diff).returncode)"
```

Only files reported by Git and their importers are in scope. The example
excludes untracked changes. Use a full scan for a dirty checkout, changed
policies or a new baseline. An empty diff selects no files. Changes outside
the supported source extensions trigger a full scan, as can credentials in
configuration files. Incremental output is a partial report.
