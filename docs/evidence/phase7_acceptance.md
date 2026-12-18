# Phase 7 acceptance review

Reviewed on 2026-12-18. Phase 7 remains in progress.

| Requirement | Evidence | Remaining work |
| --- | --- | --- |
| Day-one sandbox CLI | Prior live login, init and dev request returned 200. Sandbox meter tests cover production isolation. | Repeat a fully timed script if claiming the scene time budget passes. |
| Coding-time scanner fix | Installed CLI found the Geoapify bypass, applied a reviewed patch and rescanned cleanly. | Actual hook installation or IDE execution remains unverified. |
| PR annotations and bypass gate | [Draft PR #1](https://github.com/lohith889/LicenseGate/pull/1) failed on the seeded bypass with a line-5 annotation and SARIF artifact. The corrected revision passed. | Required branch status checks remain unverified. Cache and AI findings without policy evidence are advisory. |
| Policy review and replay | Hosted policy-review workflow passed. Human approved the later 2,900 daily allowance in chat. Policy #16 v5 replayed 33 real requests with 0 simulated refusals and no truncation. Observe request #137 and enforce request #138 returned 200 through mTLS. | Hosted packet used allowance 2 for workflow testing. It is separate evidence from the approved 2,900 rollout. |
| Second geocoder | Open-Meteo Geocoding #15 active in observe mode after human approval. Live mTLS request #132 returned London. Temporary key revoked. | Total scene elapsed time was not measured. |
| Deprecation hand-off | Real finding #1, candidate usage #19. DriftPilot scan index found one old call before migration and none afterward. Restarted TableTonight uses v2, confirmed by usage #136. | Fix PR remains pending. DriftPilot did not generate this migration. |
| Cost awareness | Hosted PR comment reported +100 modeled daily requests and +3.33% Geoapify quota. Updated comment retained its ID. | Estimates rely on execution assumptions and the reviewed policy snapshot. |
| Scanner runtime | Five in-process host-mode scans took 0.1437, 0.1181, 0.1230, 0.1560 and 0.1412 seconds. | Meets the documented local target below 1 second. This excludes process startup and CI setup. |
| Every scene within its scripted budget | Some individual checks have measured durations in PROGRESS.md. | Full timed acceptance scripts remain incomplete. |

## Running application and rollout

TableTonight runs at http://localhost:8000. The existing console HTTPS bridge
is at https://localhost:9443/console/ and forwards to the mTLS gate on 8443.
The application uses its service certificates for outbound gate calls.

The restarted application returned USD/EUR 0.93423 for 2026-12-18 through
Frankfurter v2. Usage #136 records planner-service, prod, /v2/rates, HTTP 200,
forwarded.

Before the policy rollout, SQLite backup
`backups/licensegate-20261218T165836Z.db` passed its integrity check.
The TableTonight restart cleared its in-memory reservation list.
The gate restart reset in-memory meters and enabled required policies and
mTLS. Stored usage remained available.

Policy #16 superseded Geoapify v4 and is active in enforce mode.
It has an internal daily allowance of 2,900 against the contractual quota
of 3,000 and retains the prior limit action, require_approval.
The audit actor operator-chat-approved records approval granted in chat.
The audit chain verified 110 rows and the usage chain verified 138 rows.

Phase 7 cannot be marked complete from this evidence. Branch enforcement,
the fix PR and complete scene timing evidence still need verification.
