# Evidence: Phase 3 enforcement (2026-12-18)

## Phase 6 Geoapify thresholds

Run `.venv\Scripts\python -m pytest -q tests/integration/test_geo_thresholds.py`
with LG_TEST_GEOAPIFY_KEY in the local .env for the network case.
The isolated gateway uses a test policy with an internal allowance of 20.
It advances 16 counter units locally before the first call and another two
before the 95% checks. These increments do not represent vendor usage.

| Starting count | Request | Observed result |
| --- | --- | --- |
| 16 | Search | HTTP 200, uncached |
| 19 | Batch, then partner widget | Both HTTP 503 |
| 19 | Standard search | HTTP 200 |
| 20 | Search with block | HTTP 403 |
| 20 | Search after switching to 5% overage | HTTP 200 |
| 21 | Next search | HTTP 403, LICENSE_OVERAGE_CAP_REACHED |

The network case passed in 6.70 seconds after network access was granted.
Only three lookups were forwarded in the successful run. No vendor billing
overage was tested. The offline case verified a cache miss followed by a hit
at the 80% threshold and checked attribution of the two shed calls.
The deployed Geoapify v4 policy is in observe mode, forbids caching and
requires approval at the limit. Live caching needs explicit rights and a
reviewed policy change. The deployed policy was left intact.

## Phase 6 live weather follow-up

The isolated gate test passed in 4.21 seconds with network access after a
failed sandbox run. Run from the repository root with the configured
`LG_TEST_OPENWEATHER_KEY` and outbound HTTPS access.

```powershell
.venv\Scripts\python -m pytest -q tests/integration/test_weather_failover.py --tb=line --show-capture=no
```

The test uses a two-request daily test budget and a 50% switch to limit
vendor traffic. The first NYC metric temperature request returned HTTP 200
without a failover header. The second returned HTTP 200 with
`x-lg-failover: open-meteo`. Both bodies passed finite temperature validation
at `main.temp`. Each vendor meter recorded one request. The elapsed time
includes test setup and both calls. The test uses isolated policies and
does not measure the deployed 95% threshold or service mTLS.

Commands (run from the repo root, `.venv` active):

```
python -m pytest -q -m "not network and not llm"        # 257 passed
python -m pytest -q -m network -rs                       # 9 passed, 1 skipped (Geoapify key not set)
python -m pytest -q tests/unit/test_overhead.py -s       # prints the measured latency
python -m ruff check backend scripts tests ; python -m mypy   # clean
```

## Real vendor, real enforcement
`tests/integration/test_vendor_tls.py::test_real_vendor_is_stopped_by_an_internal_allowance`:
Open-Meteo (keyless, real TLS) with an internal allowance of 3 requests per day. Calls 1 to 3 return
real 200 responses. Call 4 is refused by LicenseGate with `LICENSE_QUOTA_EXCEEDED` and is not sent
to the vendor. Meters show `daily_used = 3`, `effective_quota = 3`; usage events show three
`forwarded` and one `enforced:block:on_limit:block`.

## Same load, different vendors (engine, table-driven)
Daily quota 1,000. Outcome for a prod standard-priority request:

| Vendor archetype | 950 used | 1,000 used | 1,199 used | 1,200 used |
| :--- | :--- | :--- | :--- | :--- |
| optional, hard cap, `block` | allow | block | block | block |
| critical, `defer` | allow | defer | defer | defer |
| critical, `allow_overage` (cap 20%) | allow | allow (overage) | allow (overage) | block (cap reached) |
| standard, `degrade` | allow | shed | shed | shed |
| `alert_only` | allow | allow | allow | allow |

## Measured overhead (this machine; SQLite; in-process client; vendor double)
Several runs; the numbers vary with machine load.

| Measure | Result |
| :--- | :--- |
| Decision step (meters + `decide`), 5,000 calls | p50 0.24 to 0.48 ms, p95 0.41 to 1.14 ms |
| Whole route minus `/healthz` baseline, 300 requests | added p50 3.2 to 4.9 ms (target 5 ms) |
| Usage-event write (after the response is sent) | p50 about 8 ms (SQLite commit with a hash chain) |

These are measurements on one development machine with a test double as the vendor. They do not
include network time to a real vendor and are not a load test.

## Failover timing follow-up

Run `.venv\Scripts\python -m pytest -q -s -k failover_routes` in PowerShell.
The test times ASGI entry through the final response body, subtracting the median
of interleaved health checks from the median proxy duration. Background writes
remain enabled. Each run uses SQLite, a prod-scoped key and test doubles.

| Threshold | Primary / backup | HTTP 200 | Added p50 | Backup-only added p50 |
| --- | --- | --- | --- | --- |
| 50% | 50 / 100 | 150 of 150 | 2.728 ms | 2.719 ms |
| 95% | 95 / 55 | 150 of 150 | 2.903 ms | 2.782 ms |

Before combining the request lookups, the 95% run measured 5.360 ms added p50.
The separate TestClient route benchmark measured 4.54 ms after the change.
These single-machine measurements exclude live vendor network latency.

## Defects the work found
1. Failover rule parameter is `target_vendor` (PLAN.md, validator); the first engine read `to`.
2. `on_limit.override` in PLAN.md is a permission block; the live override needed its own field,
   `active_override`.
3. A caching rule that contradicts a contract with `max_cache_ttl_seconds: 0` is refused at
   approval by LG-E101, so it cannot reach the proxy (asserted in a test).

## Phase 6 Resend deferral and Groq downgrade

Run `.venv\Scripts\python -m pytest -q tests/integration/test_resend_groq_thresholds.py -m "network or not network"` with `LG_GROQ_API_KEY` in the local `.env` for the live case.

- **Resend (test double only, no email sent).** Internal allowance of 3 a day, `on_limit` defer, a `critical` key. Five calls returned 200, 200, 200, 202, 202. The meter stayed at 3, two requests were queued and unreadable through the API, and no call returned 403 or 429.
- **Groq (two real requests).** Isolated budget of $1.00 with a rule at 50%. The first real call kept the requested model (`openai/gpt-oss-120b`, under 50%). The meter was then advanced locally to 60% without vendor traffic. The second real call, still asking for the big model, was answered by `openai/gpt-oss-20b` and the usage event recorded `downgrade_model`. The live Groq policy was not changed.
- **Behavior to know.** The first version of this test used a $0.05 budget, and one real call took spend to 1,170% of it. At 100% the engine hands the decision to `on_limit` (here `alert_only`, so the request was allowed at the big model) and the downgrade rule is not reached. Downgrade acts between its threshold and the limit.
- Not verified live: Resend deferral against the real vendor (needs recipient authorization and a settled PII decision for the Resend policy).
