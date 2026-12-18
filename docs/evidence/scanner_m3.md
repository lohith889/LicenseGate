# M3 JavaScript and TypeScript scanner

Run from the repository root in PowerShell after installing the project dependencies.

```powershell
.venv\Scripts\python -m pytest -q tests/unit/test_scanner_m3.py
```

Each language uses the following labeled scenarios. The tests compare complete
file-to-rule mappings for the request matrix and require a single linked finding
for each credential flow. Dynamic URLs are scored separately.

| Group per language | Bypass | Clean | Dynamic |
| --- | ---: | ---: | ---: |
| Fetch, Axios methods and Axios options | 90 | 45 | 15 |
| SDK, client and scope examples | 7 | 8 | 0 |
| Four settings patterns across ten config examples | 40 | 0 | 0 |
| Direct config links and standalone rescans | 8 | 0 | 0 |
| Kubernetes fixture with a clean file | 1 | 0 | 0 |

Both languages passed 146/146 bypass precision and recall on the labeled
cases, with all 53 clean cases and 15 dynamic calls classified as expected.
The offline suite passed 594 tests including 110 M3 tests.

The M2 port checks 52 files per language for rule and file pairs. Each
language has 12 cache TTL, 5 AI forwarding, 6 PII, 5 secret logging and
8 TLS positive labels. Additional tests cover malformed syntax, dynamic
TTLs, generated literals, redaction and six file extensions.

The corpus uses controlled variations. The frontend models common static
imports, process.env, object fields, URL construction, fetch, Axios and
Groq SDK calls. It does not run a package resolver or TypeScript type checker.
Dynamic imports, callbacks, branch-dependent assignments, complex class
inheritance and framework-specific wrappers can produce missed or incorrect
findings. Independent repository review remains part of M4.

Adding groq-sdk.Groq changes the packaged Groq catalog digest. Existing pins
to older bytes require a reviewed policy update before using the new file.
