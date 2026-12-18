# M4 incremental scanner measurement

Run `.venv\Scripts\python -m scripts.benchmark_scan` from the root after editable installation.
The script generates 100 Python modules in a temporary directory. Each contains
an import, 998 assignments and one direct vendor call. The scanner only parses
the sources. No vendor traffic is generated.

| Mode | Local target | Measured | Bypass findings |
| --- | ---: | ---: | ---: |
| Full | 60 s | 7.452 s | 100 |
| One selected module | 10 s | 2.230 s | 1 |

These are single in-process wall-clock measurements on the development machine.
The full scan runs first. File generation, interpreter startup, Git and report
serialization are excluded. The incremental scan still reads and parses discovered
files to rebuild the import graph. It limits symbol resolution and flow analysis
to the selected dependency closure. A highly connected project can cost more.
This synthetic test does not cover the three independent repository reviews.

## Independent repository review

Scanned three shallow HTTPS checkouts with the installed CLI. Each scan used
`lg scan <checkout> --service <name> --host groq=api.groq.com --host open-meteo=api.open-meteo.com`.
No checkout code was run. The review used host mode, without vault fingerprints,
SDK catalogs or active policies. Results below are for the second run.

| Repository and revision | Findings | Review |
| --- | --- | --- |
| [HTTPcore](https://github.com/encode/httpcore/tree/10a658221deb38a4c5b16db55ab554b0bf731707) | 8 TLS | In both tests/_sync/test_integration.py and tests/_async/test_integration.py, lines 18–19 and 28–29 disable hostname and certificate verification for httpbin test contexts. All eight match the transport rule. They are test-only and would be noise for a production-only gate. |
| [Groq Python](https://github.com/groq/groq-python/tree/55066d94acca028c3cb74e050f2711b80ade6298) | 1 unresolved | .devcontainer/devcontainer.json starts with comments outside standard JSON. This is a parser limitation. The SDK constructs a default base URL in src/groq/_client.py lines 91 and 306. No direct bypass finding was produced for these assignments. |
| [Open-Meteo Python](https://github.com/open-meteo/python-requests/tree/c8f98cafa8ced890484550cea10c45f268dda341) | 0 | No false positives to review. openmeteo_requests/Client.py lines 76 and 139 call a session with a runtime URL. These calls were missed even as unresolved flows. A clean report cannot establish absence of vendor traffic. |

The first pass also reported an unresolved pyproject.toml in each checkout.
Parsing complete TOML documents removed all three spurious warnings and a
regression test checks that credentials after multiline arrays remain visible.
Array entries use their assignment line. The review is not an exhaustive
labeling of these projects and does not estimate population precision or recall.
