# Vendor documents: what each supplied document contains and what it lacks (2026-12-18)

Checked by reading the converted text of each file in `vendor_docs/` and comparing with the draft
the compiler produced (drafts #5 to #9 in the local database). "Needed" means the policy schema
or the PLAN.md 6.2 acceptance needs the fact. Nothing below was taken from outside the documents
except where marked.

## OpenWeather (`OpenWeather policy.pdf`, a billing guide, web pages 3 to 13 of 18)
Present: One Call gives 1,000 free calls a day shared across its APIs; extra calls are charged at
a per-call rate (the rate itself is not in the file); default daily limit 2,000, adjustable;
fixed monthly plans with per-minute and monthly limits and no overage; ODbL licence with
attribution required ("Weather data © OpenWeather"); data may be stored and processed under the
licence; One Call data updates every 10 minutes; commercial use allowed.
Missing: the **Free plan** limits (the file says only "within defined usage limits"). The
`data/2.5/weather` call that TableTonight uses is not a One Call API, so the 1,000 a day may not
apply to it; the per-minute and monthly free limits are not stated. No cache duration is given
(only "in accordance with your applicable licence"). Nothing on AI forwarding or personal data.
Draft #5: `daily_quota 1000` (p.3), `hard_cap true` (p.4), `meter requests`, attribution true.
**Risk:** `hard_cap true` is quoted from the fixed-price plan text ("calls beyond the limits are
not permitted"); One Call instead charges for extra calls. The reviewer must decide which plan
this key is on before confirming.

## Open-Meteo (`Pricing _ Open-Meteo.com.pdf`, pricing page, pages 3 to 5 of 6)
Present: free API is non-commercial, 600 calls a minute, 5,000 an hour, 10,000 a day, 300,000 a
month; paid Standard plan has no minute, hour or daily limit and 1,000,000 a month; no hard cut-off
is enforced on the monthly volume; calls are counted fractionally (more than 10 variables or more
than 2 weeks counts as several calls); data is CC BY 4.0, attribution required.
Missing: the top of the page; caching terms; AI forwarding. The schema has no field for the
**non-commercial restriction** or for the hourly limit, so neither can be enforced from the policy.
Draft #6: daily 10,000, monthly 300,000, per minute 600, attribution true, `hard_cap false`.
The monthly figure and the meter have confidence 0 (the value is not in its own quote).

## HeiGIT / openrouteservice (`HeiGIT Account policy .pdf`, Terms of Service)
Present: attribution text ("© openrouteservice by HeiGIT | Data from OpenStreetMap"); results are
CC-BY-SA 4.0 (share-alike); **personal data must not be transmitted**; one account per person;
exceeding limits returns an error, repeated excess blocks or removes the account.
Missing: every number. The file has **no daily or per-minute limits** (they are on the plans
page) and no caching terms. Not compiled: no ORS key exists yet. When it does, supply the plans
page or the limits table.

## Geoapify (pricing + terms, already compared on 2026-12-18; see `vendor_pdf_extraction.md`)
Draft #7 (v4): 3,000 credits a day, burst 5 a second, soft limit, attribution. Requests per
minute 300 has confidence 0 (derived from 5 a second). Open points from before remain: credits
versus requests, overage versus soft limit, production-use wording.

## Resend and Groq (no file supplied; public pages fetched instead)
Resend (`resend.com/docs/knowledge-base/account-quotas-and-limits`): draft #8 has 100 a day,
3,000 a month, hard cap, all with confidence 1.0 and cited.
Groq (`console.groq.com/docs/rate-limits`): draft #9 is **not trustworthy**. The page did not
yield the limits: `daily_quota 100` and `requests_per_minute 10` have confidence 0, and the meter
is `requests` although the PLAN calls for tokens. On this key the limits read from response
headers earlier were 100 requests a day and 8,000 tokens a minute for `openai/gpt-oss-120b`
(measured, not from the document). The reviewer should edit the draft or supply the limits table.

## Not supplied
Frankfurter (keyless, no stated quota), Ticketmaster (PDF exists, key does not), Calendarific.
