# Runbook (local deployment, Windows PowerShell)

Scope: one machine, SQLite, no Docker. PostgreSQL, Redis, hosted CI and a secret manager are not part of this deployment. Commands below were run on this project; items marked "not built" do not exist yet.

## Start and stop

```powershell
# Gate with mTLS required (run from the repo root)
$env:LG_MTLS_REQUIRED = "true"
.venv\Scripts\python scripts\run_gate.py --cert deploy\ca\gate.lg.localhost.pem --key deploy\ca\gate.lg.localhost-key.pem --client-ca deploy\ca\root-ca.pem --port 8443

# TableTonight (loads virtual keys from .env.tabletonight)
$env:TT_GATE_URL = "https://localhost:8443"; $env:TT_CA_BUNDLE = "deploy\ca\root-ca.pem"; $env:TT_CLIENT_CERT_DIR = "deploy\ca"
.venv\Scripts\python -m apps.tabletonight.main
```

Health: `GET http://localhost:8000/healthz` (app). Stop a process by its PID (`netstat -ano | findstr :8443`, then `Stop-Process -Id <pid>`). The gate loads active policies at startup and after policy actions made through its own API; restart it after changing the database directly.

On this machine Python cannot resolve `*.localhost`; use `https://localhost:8443`.

## Backup and restore

```powershell
.venv\Scripts\python scripts\backup_db.py --out backups     # online copy plus integrity check
```

- The copy holds encrypted vendor keys, hashed virtual keys and the audit chain. `backups/` is gitignored (`*.db`). Treat it like the database.
- The master key (`LG_MASTER_KEY` in `.env`) is **not** in the backup. Without it, vendor keys cannot be decrypted. Store it separately from the backup. Never print it or paste it into chat.
- Restore: stop the gate, copy the backup over `licensegate.db`, start the gate, then verify the chain (below).
- Not built: scheduled backups, off-machine copies, restore drill. A backup has not been restored in a drill here.

Verify the hash chains after any restore:

```powershell
.venv\Scripts\python -c "from sqlalchemy import create_engine; from app.db.session import make_sessionmaker; from app.db.models import AuditEntry, UsageEvent; from app.audit.chain import verify_chain; S=make_sessionmaker(create_engine('sqlite:///licensegate.db')); s=S(); print(verify_chain(s, AuditEntry)); print(verify_chain(s, UsageEvent))"
```

`ok=True` means no row was altered or removed from the middle. It cannot detect deletion of the newest rows.

## Certificates

- Local CA and leaf certificates are in `deploy/ca/` (gitignored). Issue service identities: `.venv\Scripts\python -m scripts.issue_tabletonight_certs`. New CA or gate certificate: `scripts\make_local_ca.py`.
- Check expiry in the console tab "Vendors & certificates" or with `openssl x509 -enddate -noout -in deploy\ca\gate.lg.localhost.pem`.
- Renewal is manual. Not built: automatic renewal or an expiry alert.

## Keys and policies

- Issue, rotate, revoke virtual keys in the console (Keys tab) or `POST /api/keys`, `/api/keys/{id}/revoke`. A revoked key returns 401 `LG_KEY_REVOKED`.
- Policy lifecycle in the Policies tab: review, approve, activate (observe first), then enforce. Retire a policy for a vendor that is gone: `POST /api/licenses/{id}/retire` with a reason (admin).
- Rotating the master key is not built.

## Common symptoms

| Symptom | Likely cause | Action |
| :--- | :--- | :--- |
| Console says check your token, even with the right one | five failed sign-ins lock the address for 5 minutes (HTTP 429) | wait five minutes, then sign in once |
| 401 `LG_MTLS_REQUIRED` | no client certificate presented | use the service's certificate from `deploy/ca/` |
| 403 `LG_MTLS_IDENTITY_MISMATCH` | certificate common name differs from the key's service | use the matching certificate |
| 403 `LG_NO_POLICY` | vendor has no active approved policy (`LG_REQUIRE_POLICY=true`) | approve and activate one |
| 403 `LG_PII_BLOCKED` | enforce mode and the request carries an email, phone or card number to a vendor with `pii_allowed: false` | remove the data, or change the policy through review |
| 502 `LG_UPSTREAM_TLS_ERROR` | vendor certificate failed verification (fails closed by design) | do not disable verification; check the vendor host |
| A TableTonight section shows `not_configured` | that vendor's key is not in the vault | add it with the seed script |

## Monitoring and alerts

- Live feed and meters: console Overview and Traffic tabs. Findings: Findings tab.
- Metrics: `GET /metrics` (admin token) returns Prometheus text: `lg_requests_total` by vendor, service and outcome, `lg_policies_loaded`, `lg_vendor_quota_pct`, `lg_uptime_seconds`. Counts only, no keys.
- Alerts: a policy `alert` rule that fires is recorded as a `POLICY_ALERT` finding (medium), once per vendor, rule and UTC day, and is visible in the Findings tab. Before this was added, alerts were produced by the policy engine but dropped by the proxy.
- Not built: sending alerts by email, Slack or webhook (the `channels` in the rule are not used), log shipping, a Prometheus server or dashboard.

## Real vendor quotas

Free quotas are small. Do not run load against them. Use internal allowances for threshold tests. Each real call in tests is marked `network`.
