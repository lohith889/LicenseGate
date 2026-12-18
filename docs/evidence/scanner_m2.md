# Phase 4 M2 Python data handling and transport

## CI reporting

The tests workflow runs `test_m2_metrics` and both language variants of
`test_scanner_m3.py::test_flows`. The job summary requires one row per rule
for Python, JavaScript and TypeScript. On a local run each language matched
the five counts below across 52 labeled files. The workflow summary command
returned 0 with all 15 rows and 1 after removing one TLS label. Hosted
publication still needs a run on a revision containing the scanner.

## Local measurement

Run from the root in PowerShell.

```powershell
.venv\Scripts\python -m pytest -q -s tests/unit/test_scanner_m2.py
```

On 2026-12-18, six tests passed. The metrics test scans 52 labeled Python
files in a temporary directory. Each file and rule pair counts once. A
predicted positive requires a proven or probable finding. An unresolved
finding cannot satisfy a positive label. Each rule is checked against all
files, including files labeled for a different rule.

| Rule | TP | FP | FN | Precision | Recall |
| --- | ---: | ---: | ---: | ---: | ---: |
| cache_ttl | 12 | 0 | 0 | 100% | 100% |
| ai_forwarding | 5 | 0 | 0 | 100% | 100% |
| pii | 6 | 0 | 0 | 100% | 100% |
| secret_logging | 5 | 0 | 0 | 100% | 100% |
| tls | 8 | 0 | 0 | 100% | 100% |

The separate tests check uncertain TTLs, unknown TLS options, changes to
policy permissions, external credential destinations, imported secrets,
depth limits, unresolved SDK calls, generated vault literals, redaction and
the cache ceiling from an activated test policy. Results measure this small
controlled corpus. Independent repository evaluation belongs to M4.

The tests workflow runs the metrics test with output enabled, captures
the table and appends it to the GitHub Actions job summary. Remote publication
requires a workflow run. This session did not push changes or run hosted CI.

## Coverage and limitations

The Python frontend tracks assignments, simple branch joins, containers,
formatted strings and nested calls. It recognizes Redis set and setex,
cache.set, cachetools TTLCache item writes, selected database and file writes,
Groq chat calls and HTTP requests, common logging methods, and explicit TLS
verification overrides. The scanner uses known hosts and gate proxy paths.
Declared sanitizers apply only to the specified data category. Policy
references identify invariant fields, without exposing source text.

PII and secret variable names are heuristics. A static finding does not
prove a request ran. Arbitrary function bodies across modules, dynamic
dispatch, aliasing of mutable objects, framework defaults, custom wrappers
and all control-flow paths are not modeled. Unknown TTLs, dynamic verification,
unrecognized chat clients with tracked input and depth cutoffs are reported.
Completely unrecognized sources and sinks can still escape detection.
