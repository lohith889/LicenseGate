# Phase 4 runtime analytics

Run `.venv\Scripts\python -m pytest -q -s tests/unit/test_analytics.py` from the project root.

The monthly test uses a simulated clock, an approved test policy with a 1,000
request quota and a 201 request internal allowance. The first 101 requests
span ten days, giving 100 intervals and ten requests per day. Another 100
requests at that pace take ten days. The measured projection was 10.0 days,
with a range of 8.33 to 12.5 days. The policy engine and API agreed.

The model divides remaining quota by observed rate. The bounds vary the rate
by plus or minus two divided by the square root of the number of intervals.
This is a sensitivity range. Confidence coverage has not been calibrated.
Observation history resets on process restart and each UTC quota boundary.
There is no model of seasonality or future demand changes.

The proxy integration test used a test double and a daily contractual quota
of 1,000 with an internal allowance of ten. Remaining counts fell from 700
to 693 over three additional proxied calls. The scanner-independent runtime
monitor recorded a suspected gap of four, plus two lifecycle notices. It did
not attribute the initial 300 consumed requests to shadow usage. Separate
cases cover malformed values, mismatched limits and reset windows, lower
vendor counts and the strict tolerance boundary.

The monitor recognizes X-RateLimit, X-Rate-Limit, RateLimit and Rate-Limit
families with decimal Limit, Remaining and Reset fields. It does not interpret
relative reset times, weighted credits, token budgets or compound headers.
Only numeric counters and fixed evidence messages are retained. Concurrent
responses, resets, retries or shared account scopes can produce differences.
Investigate before treating a finding as evidence of bypass. No live vendor
account, distributed meter or production forecast was verified here.

## Certificate monitoring and inventory

`tests/unit/test_api_bom.py` checks a simulated certificate at 31 days remaining,
the 30-day warning boundary, repeated sweeps, expiry and renewal. It checks
the audit chain and confirms that generated vendor and virtual keys and
private URL paths are absent from the authenticated inventory.

`tests/integration/test_vendor_tls.py::test_real_vendor_through_proxy` passed
against Open-Meteo. The proxy returned HTTP 200, recorded attributed usage
and supplied an observed leaf expiry later than the observation time in
the inventory. No vendor certificate was deliberately allowed to expire.
