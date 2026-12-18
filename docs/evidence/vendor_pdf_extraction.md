# Evidence: real vendor PDFs against the parser (2026-12-18)

Method: I read each vendor PDF and wrote down the policy facts by hand first. Then I ran
`scripts/compile_doc.py` (real Groq model `openai/gpt-oss-120b`, real PDFs from `vendor_docs/`,
which is gitignored) and compared the two. Values below are the parser's printed output.
Vendor documents were saved from the vendors' own pages on 2026-12-18; the PDFs are not committed.

## Ticketmaster (API getting-started page, `The Ticketmaster policy.pdf`)

| Field | Manual | Parser (confidence, page) | Result |
| :--- | :--- | :--- | :--- |
| billing.daily_quota | 5000 | 5000 (1.0, p.4) | match |
| billing.burst_limit | 5 per second | 5 (1.0, p.4) | match |
| billing.hard_cap | true (429 on quota) | true (1.0, p.5) | match |
| billing.meter | requests | requests (1.0, p.4) | match |
| limits.requests_per_minute | not stated | 300 (1.0) | **defect**: the model computed 5 x 60 |
| caching, AI forwarding, PII, environments | not in this page | flagged for confirmation | expected |

Defect fix: a number must be written in its own quote, otherwise confidence is 0 and a person
must confirm it (`value_in_quote`, test `test_number_the_model_computed_itself_is_not_trusted`).

First Ticketmaster PDF supplied (Terms of Use) had no quota or rate numbers. It does state:
24 hour removal of Event Content on owner request, caching only "for reasonable periods", and a
right to rate limit calls not made in response to user actions. These have no TTL number, so
`max_cache_ttl_seconds` stays flagged.

## Geoapify (`Pricing ... policy.pdf` + `Terms and Conditions ... .pdf`, merged into one draft)

| Field | Manual | Parser (confidence, page) | Result |
| :--- | :--- | :--- | :--- |
| billing.daily_quota | 3000 credits/day | 3000 (0.98, p.1) | match |
| billing.burst_limit | 5 per second | 5 (0.97, p.1) | match |
| billing.hard_cap | false (limits "soft") | false (0.95, p.3) | match |
| billing.meter | credits | requests (0.9, p.2) | mapped: schema has no `credits` |
| attribution required | true | true (0.96, p.9 = Terms p.3) | match |
| limits.requests_per_minute | not stated | 300 (0.0) | correctly held at 0 after the fix |
| caching, AI forwarding, PII | not stated | flagged | expected |

Run separately, the Pricing-only draft gave attribution confidence 0.0 (quote not verbatim) and
the Terms-only draft had no quota (warning LG-W204). Merging the documents resolved both.
Pages are numbered continuously across merged files (pages 1-6 pricing, 7-13 terms).

## Facts no schema field captures yet (reviewer must handle)

- Geoapify: suspension or overage charges allowed (Terms p.2) vs "soft" limits (Pricing p.3);
  ban on splitting requests across accounts (Terms p.3); production use "with some limitations"
  (Terms p.2) vs allowed (Pricing p.2); credit costs for isochrones and tiles on a page not supplied.
- Ticketmaster: `Rate-Limit-*` response headers; 24 hour removal duty.

## Test state at the time

190 unit tests passed; ruff and mypy clean. The real-model runs are not part of the unit suite.

---
Update (2026-12-18): this note covers Ticketmaster and Geoapify only. The completeness check for the other supplied documents (OpenWeather, Open-Meteo, HeiGIT) and the public pages used for Resend and Groq is in [vendor_pdf_completeness.md](vendor_pdf_completeness.md).
