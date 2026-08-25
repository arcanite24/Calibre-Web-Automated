# Design System

<!-- impeccable:design-schema 1 -->

## Overview

Calibre-Web Automated ships a single dark "library catalog" visual world, defined in `cps/static/css/cwa-theme.css`. It replaces the retired caliBlur glassmorphism theme (a 692 KB stylesheet with base64-embedded Open Sans) and re-skins the Bootstrap 3 class vocabulary the templates already use. The system is Operate-mode: restrained neutrals, one amber accent, tight typography, cover-forward grids, clean data tables.

- **THESIS:** a calm, dense catalog surface where book covers carry the color and the interface recedes; the old glass/emoji/orange-everywhere world is discarded, not polished.
- **OWN-WORLD:** warm-neutral dark surfaces, amber accent reserved for primary actions + selection, one system sans, hairline borders, soft offset elevation, 12–16 px card radii.
- **TYPE:** single system stack, weight-driven hierarchy, tabular numerals for data.
- **MOTION:** 150–250 ms ease-out on state changes only; `prefers-reduced-motion` kills all transitions.

## Architecture

- `cps/static/css/cwa-theme.css` — the design system: tokens, base, components, layout, responsive, reduced-motion. Loaded after `style.css` in `layout.html`, `http_error.html`, `shelfdown.html`.
- `cps/static/css/cwa.css` — CWA-specific fixes (kept, minimal).
- Templates keep Bootstrap 3 classes (`.btn`, `.panel`, `.table`, `.modal`, `.form-control`, `.col-*`, glyphicons) — the JS (bootstrap-table, x-editable, selectpicker) depends on them; the theme re-skins them.
- Legacy caliBlur references removed from templates; `caliBlur.css`/`caliBlur_override.css` no longer load.
- `caliBlur.js` still loads — it carries functional behaviors (back button, tooltips, mobile sidebar, direct-read); its decorative blur output (`.blur-wrapper`, `.bg-blur`, `.home-btn`, `.plexBack`) is hidden by theme CSS.

## Tokens

Defined on `:root` in `cwa-theme.css` with the `--cwa-*` prefix.

### Color

| Token | Value | Use |
|---|---|---|
| `--cwa-bg` | `#16181d` | page ground |
| `--cwa-bg-raised` | `#1d2026` | cards, panels, navbar |
| `--cwa-bg-elevated` | `#242833` | popovers, chips, dropdowns |
| `--cwa-bg-sunken` | `#101217` | inputs, wells |
| `--cwa-bg-hover` | `#262b33` | hover fills |
| `--cwa-bg-active` | `#2b313b` | pressed |
| `--cwa-ink` | `#e8eaed` | primary text (14.7:1) |
| `--cwa-ink-2` | `#a7adb8` | secondary text (7.9:1) |
| `--cwa-ink-3` | `#8b93a1` | muted text (5.7:1) |
| `--cwa-accent` | `#e0a33c` | amber — primary actions, selection |
| `--cwa-accent-hover` | `#eab256` | |
| `--cwa-accent-ink` | `#16181d` | text on amber |
| `--cwa-accent-soft` | `rgba(224,163,60,.14)` | selection fills |
| `--cwa-border` | `#2c313c` | hairline |
| `--cwa-border-strong` | `#3a4150` | inputs, active borders |
| `--cwa-success` | `#4caf7d` | |
| `--cwa-warning` | `#e6a23c` | |
| `--cwa-danger` | `#e05d5d` | |
| `--cwa-info` | `#5b9bd5` | |

Legacy tokens (`--color-secondary`, `--color-primary`, `--color-background`, etc.) map to the new palette in the same `:root` block — templates still reference them (106+ usages) and they must resolve.

### Type

- One family: system stack (`-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`). No display face; weight drives hierarchy.
- Scale (fixed rem, ratio ≈ 1.18): 12/13/14/17/20/24/28 px via `--cwa-text-xs … 3xl`. 16 px root (`html { font-size: 16px }` — overrides Bootstrap 3's 10 px root).
- Tracking: `-0.02em` on headings; body 0.
- Data: `font-variant-numeric: tabular-nums` on tables and stats.

### Elevation

Offset + blur, never hard blocks: `--cwa-shadow-sm/md/lg` (e.g. `0 4px 12px rgba(0,0,0,.4)`). Focus ring is `--cwa-focus` = 3px accent-soft + 1px accent-border.

### Radii

8 px small (buttons, inputs), 12 px medium (cards, panels), 16 px large (modals, login/error cards), `999px` pills (badges, tags, segmented controls).

### Motion

`--cwa-dur: 180ms`, `--cwa-ease: cubic-bezier(0.22, 0.61, 0.36, 1)`. Transitions on color/background/border/box-shadow/transform for state feedback only. `@media (prefers-reduced-motion: reduce)` zeroes all animation/transition durations.

## Components

All components have default, hover, focus (visible ring), active, and disabled states unless noted.

- **Buttons** (`.btn` + `.btn-default/primary/success/warning/danger/info/link`): 8 px radius, 7×14 padding, soft shadow. Amber is the primary accent with dark ink. Segmented sort controls (`.filterheader .btn`) are neutral until `.active`.
- **Navbar**: 56 px raised bar, hairline bottom border, brand 17 px/700, icon-before-text links with hover accent. Mobile: wraps to full-width stacked rows (header row, search, drawer).
- **Sidebar** (`.navigation`): uppercase micro-labels for sections (BROWSE/SHELVES/MAGIC SHELVES), 13 px links with 10 px icon gap, amber active pill (`.active` = accent-soft bg + amber text), shelf counts right-aligned tabular. Duplicate badge = danger pill. Mobile: collapses into the navbar toggle drawer (intention.js moves it; `col-sm-2.sidebar-collapsed` hidden).
- **Book grid**: covers at 2:3 aspect, object-fit cover, 8 px radius, hover lift (`translateY(-2px)` + shadow-md). Meta: title 13 px/600 (2-line clamp), author + series muted 12 px. Read badge = success pill top-right.
- **Book detail**: `book-detail-card` (raised, 18 px radius, no blur), cover shadow-md, title 28 px/700, `meta-chip` elevated panels, `meta-pill` pills for tags/shelves, `action-icon-btn` 44 px icon squares.
- **Tables** (`.table` + bootstrap-table): uppercase micro headers, hairline rows, hover `--cwa-bg-hover`, tabular numerals. Bulk action bar (`.bulk-action-bar`) = wrapped flex of buttons.
- **Forms**: sunken inputs, 8 px radius, amber focus ring. Checkboxes/radios `accent-color: var(--cwa-accent)`. `.pill` toggles = pill buttons. Selects get a chevron background.
- **Panels/cards**: raised bg, 12 px radius, shadow-sm, heading on elevated bg.
- **Modals**: raised bg, 16 px radius, shadow-lg, backdrop `rgba(10,11,14,.6)`. Status modals (success/error/execute) use semantic soft fills + solid semantic headers.
- **Alerts/flash**: semantic soft backgrounds + tinted borders (info/success/warning/danger), 12 px radius, dismissible close.
- **Pagination**: centered pill buttons, amber active, jump-dropdown elevated.
- **Dropdowns**: raised, 12 px radius, shadow-lg, icon-before-text items, amber hover.
- **Login card**: 420 px centered raised card, 16 px radius, shadow-lg, full-width amber primary, `login-oauth` outlined buttons with brand SVGs.
- **HTTP error**: centered card, 4.5rem amber error code, return-home primary.
- **Stats**: `cwa_stats_section` cards, `cwa_stats_value` amber tabular numbers, `.stats-tabs` wrap on mobile.
- **Duplicates**: `duplicate-group` cards, `book-item` elevated with accent selected state, `book-action-btn` info-tinted, resolution modals.

## Surfaces

- **Library**: home grid (`index.html`), search results (`search.html`), book table (`book_table.html`), listing pages (`list.html`/`author.html`/shelves), detail (`detail.html`), duplicates (`duplicates.html`), magic shelf editor.
- **Admin**: `admin.html` (grouped `admin-actions` cards, no emoji headings), `cwa_settings.html` (35 section headers), config pages, user table/edit, tasks, stats suite.
- **Auth**: login card, register, http error.
- **Readers**: read/pdf/txt/cbr/djvu/audio — self-contained viewer chrome, inherit navbar.

## Do's

- Use `--cwa-*` tokens for every color/spacing/radius; never hardcode hex.
- One accent (amber) for primary actions + selection only; semantic colors for their states.
- Dark surfaces with hairline borders; elevation via offset+blur shadows.
- Cover-forward: covers are the color on library surfaces.
- Preserve Bootstrap 3 class names (JS dependency); restyle via theme CSS.
- Keep inline `style=` only for functional display toggles; layout goes in the theme.

## Don'ts

- No glassmorphism/backdrop-blur decoration (blur-wrapper hidden).
- No emoji in headings or as icon substitutes; use glyphicons (kept for JS compat) or SVGs for brand marks.
- No side-tab accent borders (colored 3-4px border-left on cards/alerts) — use hairline borders + semantic fills.
- No hardcoded light-theme colors (`#fff3cd`, `#d1ecf1`, `whitesmoke`) on dark surfaces.
- No bounce/shake keyframe animations.
- Don't reintroduce `caliBlur.css`/`caliBlur_override.css` loads; map legacy `--color-*` vars instead.
- Don't set `html` font-size below 16px (Bootstrap 3's 10px root breaks rem semantics).
