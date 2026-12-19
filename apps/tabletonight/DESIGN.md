# TableTonight page: "Box office" design notes

The page is `static/index.html`. Edit `static/evening.css`, then run `node scripts/build_tabletonight.mjs`, which inlines the CSS and fonts into the `<style id="evening">` slot. Ticket photos load from `/static/img/`.

## Tokens

| Token | Value | Use |
| :--- | :--- | :--- |
| `--ground` | `#ebedec` | Page background (cool concrete grey, not cream) |
| `--ink` | `#111312` | Text, masthead, hero and box-office bands, rules |
| `--surface` | `#fff` | Form surfaces and event stubs only |
| `--marquee` | `#ffc629` | The only accent: primary buttons, focus ring on ink, bulb row |
| `--stock-salmon` / `--stock-mint` / `--stock-blue` | `#f3c9b8` / `#cfe3d6` / `#d3dbef` | Ticket paper stocks: hero stubs and event stub numbers |
| `--ok` / `--partial` | `#2f6b45` / `#9a5b00` | LicenseGate status dot only |

Corner radius: 0 for tickets and sections, 4px for inputs and buttons.

Measured contrast (WCAG): ink on yellow 11.9:1; muted text on the ground 7.1:1; muted text on ink 9.9:1; input border on white 3.9:1.

## Type

- **Big Shoulders** (display, uppercase): headline, section titles, buttons, ticket words.
- **Public Sans** (body).
- **Courier Prime** (ticket print, labels, status line, attribution), with tabular figures.

All three are OFL fonts from fontsource, bundled in `static/fonts/` with their licences.

## Rules that keep it from reading as generated

- No cream ground with a serif display face. No one-word italic or colour swap in headlines. No numbered eyebrow labels. No decorative arrows, gradient text, glow or emoji icons.
- Use containers only for interaction: the plan bar, form fields and event stubs. Results are columns split by rules.
- One signature motion: the ticket strip. It animates `transform` only, pauses on hover and stops under `prefers-reduced-motion`. There is no on-page pause button, so a keyboard-only user cannot pause it (WCAG 2.2.2 asks for a pause control on motion that lasts over 5 seconds). Don't add scroll or hover animations elsewhere.
- Each row holds its ticket set twice and moves by -50%. Use `margin-right` on tickets, not flex `gap`, and keep the stock and tilt patterns a divisor of 8, so the loop has no visible jump.
- Restyle vendor results with CSS only. The browser test reads exact `innerText` (for example "Cafe One (5 min walk)"). Flex, float or absolute positioning on the inner `small` adds a line break to that text. Stub numbers come from CSS counters in `::before`, which `innerText` ignores.

## Image honesty

The hero photos are AI-generated (see `static/img/CREDITS.txt`) and are decorative. Tickets show category words only: no event names, dates, prices, real venues, logos or recognisable people. The footer says the photos are AI-generated. Real events appear only in "What's on", from the API. Do not hotlink vendor images: the browser would fetch them around the gate.
