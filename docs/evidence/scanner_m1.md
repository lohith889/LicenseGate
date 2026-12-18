# Phase 4 M1 Python scanner evidence

Run from the repository root in PowerShell.

```powershell
.venv\Scripts\python -m pytest -q tests/unit/test_scanner.py tests/unit/test_scanner_m1.py
.venv\Scripts\python -m pytest -q -m "not network and not llm"
.venv\Scripts\python -m ruff check backend scripts tests
.venv\Scripts\python -m mypy
```

## Ground truth

On 2026-12-18 the offline suite passed 478 tests including 219 scanner tests.
The 214 labeled cases produced 146 true positives, 53 true negatives, no
false positives or missed bypasses, and 15 unresolved results as expected.
Bypass precision and recall were both 146/146 (100%). All 51 generated
credential placements were detected across the linkage, vault, same-line
and SDK tests. Ruff and mypy passed. Network and LLM tests were excluded.

These counts come from the fixed labels in the tests. Each positive expects one
bypass. Clean cases expect no findings. Dynamic targets expect an unresolved
finding and are scored separately. The fixture test also checks the clean file.

| Test group | Bypasses | Clean | Dynamic |
| --- | ---: | ---: | ---: |
| HTTP clients, methods, URL forms | 90 | 45 | 15 |
| Config links | 8 | 0 | 0 |
| SDK, scopes, sessions and class methods | 7 | 8 | 0 |
| Four settings flows across ten config examples | 40 | 0 | 0 |
| Reviewed vault and sample repository | 1 | 0 | 0 |
| Total | 146 | 53 | 15 |

The other five scanner tests cover discovery, catalog integrity, credentials
on the same line, ambiguous definitions and SDK credential confidence.
The eight config-link tests repeat the scan after removing the calling file
to check standalone detection. All planted keys are generated at runtime.
The reviewed-vault case uses an isolated SQLite database, encrypted key,
review and activation APIs, and the packaged YAML files. It expects one
finding at service.py line 7 linked to deploy/k8s.yaml line 3.

## Scope

The corpus uses controlled variations. It does not measure performance on
independent repositories. Python resolution follows simple assignments,
named imports, settings attributes and client instances with up to four
module index passes. It does not model arbitrary function arguments, return
values, reflection, runtime secret managers or all branch-dependent flows.
SDK findings identify client construction. They do not prove a request ran.

Configuration tests cover literal data in dotenv, JSON, YAML, TOML, INI,
Compose, Dockerfile ENV, Kubernetes, Helm values, CI and Terraform. The
scanner does not render templates, evaluate HCL, execute build steps or
resolve every multiline construct. Ambiguous definitions stay unresolved.
The caller supplies the service and local root. Ignored files are outside
the scan. Remote and archive input, hostile-parser hardening and large
repository benchmarking remain later milestones.
