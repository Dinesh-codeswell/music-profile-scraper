# Plan — IG Engagement module: token consistency + desktop version

## Context
Two separate EPK surfaces touch Instagram engagement:

1. **Songdew EPK reference** — `epk-profile/` (Poppins, `#0037FF` primary, `#F9F9F9` surface, mobile-first `377px` seat). The canonical mobile spec lives in `epk-profile/components/engagement-panel/ig-engagement-panel.html` and `epk-profile/styles.css`.
2. **Artist Import Studio** — `frontend/` (`C:\songdew-import-studio`). Transform Design System: `Plus Jakarta Sans`, ink/paper/steel/blush palette, `2px ink border` card language, `0px` card radius, no shadows, `stat-chip` / `pill-icon.instagram` patterns in `frontend/styles.css`. The IG panel shipped as a one-off in `frontend/components/ig-engagement-panel.html` with its own tokens, gradient header, and soft shadows — inconsistent with the rest of the app.

Both the user's latest message and the historical session point at the **frontend** component: fix token/UI-UX consistency there, then build a desktop version to the desktop conventions already used in that app.

## Reference dimensions already established
| Surface | Desktop outer card | Inner content strip | Source |
|---|---|---|---|
| Artist Import Studio (frontend) | `560px` `.desk-stage` (padding `16px`) | `528px` `.strip` (padding `0 24px`) | `frontend/components/comp-reach.html` |
| Songdew EPK ref (epk-profile) | `377px` `.epk-page` (mobile seat) | `329px` `.epk-banner` / `.m-strip 345px` | `epk-profile/styles.css`, `comp-reach.html` |

For the **desktop IG component** in `frontend/`, match the `560/528` convention so it sits alongside other desktop components. For the **mobile IG component**, match the `377` seat with a `345px` inner card, consistent with `comp-reach.html` mobile and the Songdew EPK mobile seat.

## Step 1 — Token & UI-UX consistency (mobile, `frontend/components/ig-engagement-panel.html`)
Current inconsistency:
- `:root` uses its own palette (`--blue`, `--ink`, `--body`, `--soft`, `--line`, `--tint`, `--surface`, plus unused `--accent/#f58529`, `--green`, `--red`), Poppins, soft `box-shadow`, gradient IG header, `border-radius:20px` panel.
- App system uses `Plus Jakarta Sans`, ink/paper/steel/blush tokens, `border:1px solid var(--line)` / `2px ink` cards, `0px` radius, no shadows, `.stat-chip` with `b` big-number pattern, `.pill-icon.instagram`.

Fix (keep IG provenance legible; do **not** rewrite the IG-gradient header into ink — that erases platform identity):
1. Replace `:root` with app-aligned subset: `--ink`, `--body`→map to steel-gray, `--soft`, `--line`, `--tint`, `--surface`→paper-white, `--font-sans: 'Plus Jakarta Sans', ...`, `--radius:12px`, `--shadow:none`.
2. Body background → `var(--surface)`; remove the gradient page background; `color:var(--ink)`.
3. `.panel` → `max-width:560px` (desktop default) with `border:1px solid var(--line); border-radius:var(--radius); box-shadow:var(--shadow)` — matches `.desk-stage` border/radius language.
4. Header: keep IG gradient (platform cue) but flatten the overlay to a single `inset` gradient and re-tone identity text contrast so it's legible; avatar `border:2px solid` (app's ink-border language) instead of the soft shadow ring.
5. Stats block: adopt `.stat-chip`-like rows (`b` big number + small steel-gray label) instead of the dark engagement-card; reuse app's `gap` spacing conventions.
6. Reels/list rows: use app's inline-row / `gap` conventions, same icon `fill:var(--soft)` treatment, same chip-like stat badges.
7. Footer: ink/soft palette, hairline top border — consistent with app footnote patterns.

Do **not** import `frontend/styles.css` into this standalone HTML (it is intentionally self-contained for embed/iframe preview). Instead, mirror the token names and values so it is visually consistent when dropped into the app.

## Step 2 — Desktop version (same file, guarded by a desktop stage, or new file)
Decision: build the **desktop** variant into the same self-contained HTML as a second stage, behind a desktop stage wrapper `desk-stage` (mirrors `comp-reach.html`). Mobile remains the default focused view; desktop adds room for richer detail.

Desktop layout (target `560px` outer, `528px` inner), top to bottom:
1. **Header (IG gradient)** — avatar (larger, ~88px), name uppercase, `@handle`, followers with `M`-suffix, `Verified` pill using app `.badge`-like treatment but in IG accent, category tag.
2. **Identity strip** — bio line, external link pill (open profile), category chip — more room than mobile so bio can be 2 lines.
3. **Engagement stat cards** — 4 cards in a row: Median plays, Median likes, Median comments, Engagement rate (highlighted). Each card uses the app `.stat-chip` pattern (big `b` number + small label), with a hairline card border. Add a small "methodology" footnote line under the row: `(likes + comments) / followers · median · last 10 non-pinned reels · N pinned excluded`.
4. **Recent reels / posts grid** — richer than mobile: each reel shows thumbnail (with play icon + duration badge), caption (2-line clamp), timestamp, and a stats row of icon+number chips (plays / likes / comments) — **no text labels** on the chips (the user explicitly asked to remove the labels to prevent overflow). Add a "View on Instagram" link row.
5. **Footer** — fetched-at timestamp, source handle link, scrape-method note (logged-out profile + reels; grid posts login-walled).

Richer details justified by desktop space:
- Engagement rate card highlighted with IG accent tint.
- Methodology pill (small, tinted) explaining median-vs-mean and pinned-exclusion — mirrors the Songdew EPK spec comment block.
- Pinned vs non-pinned reel differentiation (pinned gets a left accent border + a "pinned" chip).
- External link to artist's IG profile as a pill.

## Step 3 — Verification
- Render both variants via Chromium headless to PNG.
- Visually confirm: no overflow on reel captions or stat chips; avatar + images load; desktop card sits at `560/528`; mobile card sits at `377`-seat inner; colors match app ink/paper/steel with IG gradient header as the only accent.
- Confirm icons are icon+number only on reel stats (labels removed).

## Files to touch
- `frontend/components/ig-engagement-panel.html` — token + UI-UX fix (mobile) + desktop stage.
- Optionally `frontend/styles.css` only if a shared token is missing — **not expected**; the existing system already has what we need.

## Out of scope (per user)
- Backend scrape/storage of IG assets is already done (user confirmed assets are fetched and working). Do not re-scrape.
- Do not create new dependencies or new files unless a desktop-only file is clearly cleaner than one guarded stage — prefer a single self-contained HTML with a desktop stage.
