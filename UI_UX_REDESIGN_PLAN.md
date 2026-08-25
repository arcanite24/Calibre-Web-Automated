# CWA UI/UX Redesign — Plan & Backlog

**Goal:** Replace Calibre-Web Automated's dated Bootstrap-3 glassmorphism UI with a modern library-catalog dark interface — restrained neutrals, one accent, tight typography, cover-forward grids, clean data tables — applied consistently to every surface, with all functionality, routes, JS behavior, and i18n preserved, verified in-browser on desktop and mobile.

**Direction (user-pinned):** Modern library-catalog dark UI · Operate mode · Full backlog execution.
**Method:** Impeccable skill (init → new-work → craft floor → verify) on the existing server-rendered Flask/Jinja2 + Bootstrap 3 stack. CSS is the primary lever; template surgery reserved for structural problems (emoji headings, side-tab borders, inline styles, nav restructure).

---

## Assessment Summary (evidence)

| Dimension | Finding |
|---|---|
| Stack | Flask + Jinja2, ~70 templates, Bootstrap 3 (`libs/bootstrap.min.css`), jQuery, glyphicons |
| Theme | `g.current_theme = 1` hard-forced (cps/admin.py:148) → caliBlur.css (8,807 lines, 692 KB, base64-embedded Open Sans) + caliBlur_override.css; theme switcher disabled until v5 |
| Home page | 64 book cards, 93 inline `style=` attrs, 228 glyphicon spans, 4 emoji, body `rgb(71,71,71)`, navbar `rgba(0,0,0,.6)`, primary `#f9be03` |
| Admin | Emoji in every section heading (`Users 👤`, `Configuration ⚙️`, `Administration 🚀`…), 28px bold h2, side-tab accent borders |
| Detector | 20 findings: 14 side-tab borders (config_edit, cwa_settings, cwa_library_stats, cwa_user_activity…), 4 overused fonts, bounce-easing, broken image (regex-mode undercount) |
| Fonts | Open Sans (Regular/Semibold/Bold) embedded as base64 in caliBlur.css; `plex-icons-new` icon font; Glyphicons Halflings; Grand Hotel display face |
| Nav | Top navbar (search, advanced search, external sources, upload, tasks, admin, refresh, account) + left sidebar (14 browse items + shelves + magic shelves with emoji icons) |
| Layout | `layout.html` shell; pages extend it; `col-sm-2` sidebar / `col-sm-10` content; inline `<style>` blocks in index.html, book_table.html, detail.html |

## Key decisions

1. **Keep the Bootstrap 3 class vocabulary.** Templates are 100% BS3-class-based and heavy JS (bootstrap-table, x-editable, selectpicker) depends on those classes/behaviors. Rewriting every template's classes is high-risk and unnecessary. The visual world is replaced via a comprehensive design-system CSS layer that reskins BS3 components app-wide, plus targeted template fixes where the markup itself is the problem.
2. **Retire caliBlur.css (692 KB glassmorphism + base64 fonts).** Replace its load with a lean, token-based theme. Port only the *functional* behaviors from caliBlur.js (advanced-search placement, back button, scroll behaviors) into a small compatibility file; drop decorative blur.
3. **System font stack.** Self-hosted tool; base64 Open Sans costs 692 KB per page load. Use a disciplined system stack (SF/Segoe/Helvetica) with Open Sans fallback; single family, weight-driven hierarchy (Operate mode).
4. **Icons:** keep glyphicons (a real, consistent icon font — the JS and markup depend on the class names); replace *emoji-in-headings* with proper icon/typographic treatment; standardize icon sizing.
5. **New theme file:** `cps/static/css/cwa-theme.css` — tokens, base, components, layout polish. Loaded after `style.css`; replaces caliBlur/override links in layout.html + 3 other templates that reference them.
6. **Verify at every phase boundary** via the dev container (`localhost:8084`, live-reload binds) — desktop + mobile screenshots, then `detect.mjs` at the end.

---

## Backlog (execution phases)

### Phase 0 — Foundation: design tokens + base styles
- [ ] 0.1 Create `cps/static/css/cwa-theme.css`: token block (`:root`) — colors (neutral ramp + one accent derived from existing orange identity), spacing scale, radii (12–16px cards, pills for small controls), elevation (offset + blur shadows), type scale (1.125–1.2, tracking floor −0.02/-0.03em), motion (150–250ms, exponential ease-out)
- [ ] 0.2 Base resets: body bg/ink, link colors, selection color, caret color, scrollbar styling, focus-visible rings, underline offset, tabular numerals for data
- [ ] 0.3 Wire into `layout.html`: load `cwa-theme.css` after `style.css`; remove caliBlur.css/caliBlur_override.css links (theme forced to 1 → unconditional load)
- [ ] 0.4 Update `detail.html`, `shelfdown.html`, `http_error.html` caliBlur references
- [ ] 0.5 Port functional caliBlur.js behaviors → `cps/static/js/cwa-compat.js`; drop decorative blur; update layout.html script block
- [ ] 0.6 Restyle BS3 primitives app-wide: buttons (default/primary/success/warning/danger + hover/focus/active/disabled), form controls, inputs, selects, checkboxes/radios, labels, badges, tooltips, alerts, panels→cards, modals, dropdowns, pagination, breadcrumbs, navs, tables

### Phase 1 — App shell: navbar + sidebar + content
- [ ] 1.1 Restructure `layout.html` top navbar: brand, prominent search, action cluster (upload, tasks, admin, refresh, account), active states, focus/keyboard nav, mobile collapse behavior
- [ ] 1.2 Restructure sidebar: clear sections (Browse / Shelves / Magic Shelves), active states, hover, duplicate-count badge as proper pill, shelf counts styled, remove emoji icons from magic-shelf labels
- [ ] 1.3 Content area: consistent max-width + gutter, heading hierarchy (kill 28px admin h2), section rhythm (more space above headings than below)
- [ ] 1.4 Flash messages: standardized alert component (info/success/warning/error), dismissible, consistent placement
- [ ] 1.5 Pagination: clean control set (prev/next, page numbers, jump dropdown), keyboard/focus, aria labels
- [ ] 1.6 Footer/version strip if present

### Phase 2 — Library surfaces (cover-forward)
- [ ] 2.1 `index.html` book grid: consistent cover aspect, hover elevation, title/author/series/rating hierarchy, read badge, discover (random) section, sort filterheader as segmented control
- [ ] 2.2 `detail.html`: cover-forward layout, metadata sections (about/series/tags/languages/publishers/identifiers), action button cluster (read/download/email/shelf), KOReader progress, related editions; strip inline `<style>` blocks into theme CSS
- [ ] 2.3 `book_table.html` (list view): clean data table — header hierarchy, row hover, density, inline-edit affordances, bulk action bar (merge/edit/archive/read/delete/shelf), sticky toolbar
- [ ] 2.4 `search.html` + `search_form.html` (advanced search): modern query builder, filter rows, clear/save actions
- [ ] 2.5 `list.html`, `author.html`, shelf pages, category/series/language/publisher/rating/format listing pages
- [ ] 2.6 `duplicates.html`: duplicate-group cards, compare view, resolve actions
- [ ] 2.7 `magic_shelf_edit.html`, `shelf_edit.html`, `shelf_order.html`: rule editor styling

### Phase 3 — Admin & settings
- [ ] 3.1 `admin.html` (`/admin/view`): remove emoji from headings, section cards with real hierarchy, user table, version info panel
- [ ] 3.2 `cwa_settings.html` (102 KB — largest template): section nav, form-group consistency, kill side-tab borders, collapse long sections, consistent controls
- [ ] 3.3 `config_edit.html` (basic + advanced configuration), `config_view_edit.html`, `config_db.html`: form layout, save/cancel actions, validation states
- [ ] 3.4 `user_table.html` / `user_edit.html` / `register.html` / `profile_pictures.html`: table + form styling, role checkboxes
- [ ] 3.5 `tasks.html`: task list/queue, status chips (waiting/running/success/error), progress
- [ ] 3.6 `email_edit.html`, `schedule_edit.html`, `logviewer.html`, `external_sources.html`, `kosync_plugin.html`, `hardcover_review_matches.html`
- [ ] 3.7 CWA stats suite: `cwa_stats*.html`, `cwa_library_stats.html`, `cwa_user_activity.html`, `cwa_api_stats.html`, `cwa_convert_library.html`, `cwa_epub_fixer.html`, `cwa_ai_metadata_audit*.html`, `cwa_list_logs.html`, `cwa_read_log.html` — stat cards, tables, tabs, chart containers

### Phase 4 — Auth, readers, errors
- [ ] 4.1 `login.html`: focused centered card, brand mark, error/alert states, OAuth buttons, remote-login link, register link
- [ ] 4.2 `http_error.html`: designed error page (404/500), consistent with theme
- [ ] 4.3 Reader pages (`read.html`, `readpdf.html`, `readtxt.html`, `readcbr.html`, `readdjvu.html`, `listenmp3.html`): consistent reader chrome, controls
- [ ] 4.4 `remote_login.html`, `generate_kobo_auth_url.html`, `image.html`, `book_exists_flash.html`, `modal_dialogs.html`

### Phase 5 — Slop & consistency sweep
- [ ] 5.1 Kill all 14 detector side-tab accent borders (config_edit, cwa_settings, cwa_library_stats, cwa_user_activity, etc.)
- [ ] 5.2 Kill emoji-in-heading pattern across all 10 templates (replace with typographic/icons)
- [ ] 5.3 Remove overused-font declarations (Arial/Open Sans hard-codes) → tokens/system stack
- [ ] 5.4 Fix bounce-easing + broken-image findings
- [ ] 5.5 Sweep inline `style=` attributes on shared pages into theme classes (home: 93, admin: 33, detail: 28, cwa-settings, user pages)
- [ ] 5.6 Standardize tooltip/copy edge cases; clarify ambiguous labels only where the copy is a UX bug

### Phase 6 — Responsive & accessibility
- [ ] 6.1 Mobile: navbar collapse, sidebar → off-canvas/drawer, book grid column counts, touch targets ≥44px, no horizontal scroll
- [ ] 6.2 Tablet breakpoints, text-scaling robustness (no fixed widths on content)
- [ ] 6.3 A11y: contrast ≥4.5:1 (body/placeholder/secondary), visible focus everywhere, semantic headings, aria on nav toggles/dropdowns, `prefers-reduced-motion` handling
- [ ] 6.4 Keyboard walk: search, nav, tables, modals, pagination

### Phase 7 — Verification & ship
- [ ] 7.1 Browser verification round 1 (desktop + mobile): home, book grid, detail, search, admin, cwa-settings, stats, login, tasks, duplicates — screenshot each, fix material gaps in one batch
- [ ] 7.2 Browser verification round 2: confirm fixes, capture final evidence
- [ ] 7.3 Run `detect.mjs --json cps/templates` + CSS scan; fix mechanical findings
- [ ] 7.4 Document the new system: DESIGN.md (documenter flow), surface brief
- [ ] 7.5 Cleanup: remove dead caliBlur artifacts (css + js), stale references, verify live stack untouched

---

## Constraints

- Preserve every route, form, JS behavior, and i18n string; no new build toolchain.
- Live stack (`localhost:8083`) must not be touched during UI work — dev instance (`:8084`, repo-bound) is the iteration target. Live app.db WAL/bind-mount hazard documented in PRODUCT.md.
- Server-rendered only; CSS + Jinja edits. No framework migration.
- Dark-first; light theme optional later (out of scope).
- Bootstrap 3 class names stay (JS/plugin dependency); reskin via CSS layer.

## Acceptance

- Every template renders without JS errors in the dev instance, desktop + mobile.
- Detector findings at 0 (or only justified false positives).
- No emoji headings, no side-tab borders, no 28px admin h2, no inline-style sprawl on shared surfaces.
- Cover-forward library, clean data tables, consistent forms/modals/alerts/buttons app-wide.
- WCAG AA contrast + visible focus + keyboard nav on the shipped surfaces.
