# LicenseGate Console — Design System & Component Notes

Reference: attached mint / lavender / matte charcoal bento dashboard.
Rule: **borrow the visual grammar, never decorative artifacts.** Every mark, dot, hatch,
arrow, and control on LicenseGate must represent real data or trigger a real action.

## 1. Color Palette (strictly semantic + theme tokens)

| Token | Hex | Role |
| :--- | :--- | :--- |
| `--bg` | `#d4dcd3` | Outer sage-mist canvas separating rounded cards |
| `--dark` | `#212221` | Sidebar shell, Sign-in card, primary analytics cards |
| `--dark-2` | `#272b29` | Recessed controls inside dark cards |
| `--surface` | `#eff2ee` | Default card surface |
| `--surface-bright` | `#ffffff` | Highlighted light cards (Rule timeline, Policy review, Modal) |
| `--recessed` | `#dfe4df` | Pill rows, table hover, inactive tracks, secondary inputs |
| `--mint` | `#a2f4a7` | Primary positive/healthy surface, active nav pill, active CTA, cache/ok series |
| `--lavender` | `#b39efa` | Secondary analytical surface, shed/forecast/secondary series, role accent |
| `--ink` | `#151716` | Primary text, bold display numerals, used arc/bars |
| `--ink-2` | `#444c47` | Secondary text, endpoints |
| `--muted` | `#67706a` | Captions, table headers, inactive states |
| `--crit` / `--crit-bg` | `#b92b2b` / `#fae6e6` | Only for >= 100% quota breach, validator errors, revoked keys, high findings |
| `--warn` / `--warn-bg` | `#8c5200` / `#fdf0d6` | Only for >= 80–95% warnings, `in_review`, shed/degrade notices |

## 2. Typography and composition

The reference pairs geometric, rounded lettering with large, tightly spaced numerals and lighter captions. Outfit Variable is our locally bundled interpretation. Segoe UI and sans-serif provide fallbacks. Keep paths and key prefixes monospace.

| Element | Size | Weight | Tracking |
| --- | --- | --- | --- |
| Request total | clamp(54px, 5.2vw, 84px) | 500 | -0.04em |
| Tile value | clamp(26px, 2.35vw, 40px) | 500 | -0.03em |
| Card heading | clamp(21px, 1.85vw, 30px) | 500 | -0.025em |

Use tabular digits for changing totals. A soft radial shadow on sage grounds two staggered columns. Statistics span the upper left, requests sit upper right, and the white timeline extends down beside quota usage. Desktop cards use 38px corners, 24px padding and 22px gutters. At 760px and below these become 26px, 17px and 14px. Stack the colored tiles and let controls wrap.

## 3. From reference to console

| Reference | Console component | Behavior and visual meaning |
| --- | --- | --- |
| Sales statistics and monthly pill | Request statistics | Group by service or vendor. The total covers the feed. The three largest groups share a scale. Mint shows forwarded and cached requests, lavender shows other decisions. Hatching fills the gap to the largest group. |
| Transaction strip, avatars and overflow | Recent requests | Use the space for request navigation. Inspect one event at a time, browse older entries, resume live updates or open vendor traffic from the recessed row. |
| Balance, paired circular arrows and gauge | Quota usage | Cycle vendors. Warm orange (`#E87530`) shows remaining capacity. Charcoal shows usage and turns red at the limit. White dots mark policy thresholds. The diagonal arrow opens filtered traffic. Show missing quotas explicitly. |
| Forecast milestones | Rule timeline | Keep the selected vendor and mode visible. Connect policy conditions with a fine line. Hollow nodes indicate standby. Highlight active rules and show limit behavior when a quota exists. |
| Mint price and progress track | Cache hit rate | The hatched fill measures cache hits divided by recent requests. Show the sample size and leave the percentage unavailable for an empty feed. |
| Lavender forecast and area chart | Policy coverage and activity | Show enforced and observe counts. Plot requests per minute over eight buckets ending at the latest event. The point marks the final bucket. |
| Dark line-chart card | **Request & decision timeline** (`Traffic`) | Adaptive time buckets (`Volume`) and per-request `Latency` with dashed `p50` line + hover tooltip. |
| Horizontal stacked bar card | **Decision breakdown** (`Traffic`) | Toggle `Service` / `Vendor`; **clicking any row filters the event log below** (click again to clear). |
| Master-detail split + colored tiles | **Policy review** (`Policies`) | **Validator tile turns Mint (clean), Amber (warnings), or Coral-red (errors)** instead of always green. Lavender **What-if replay** tile shows real replay delta. Collapsible dark `+ Onboard` LLM drawer. |
| Inline table cards | **Keys / Findings / API-BOM / Alert Modal** | Same radii, palette, tabular alignment; real `Rotate`/`Revoke`, triage actions, JSON export, and 100% modal with all 6 Plan 3.6 `on_limit` modes. |
| Dead decorative arrows (`↗`) | **Removed on static tiles** | Keep static metric tiles free of navigation controls. The timeline badge is an icon. |
