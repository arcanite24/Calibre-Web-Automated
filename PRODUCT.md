# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack
Existing codebase: Python 3.13 Flask app, Jinja2 server-rendered templates, Bootstrap 3 + jQuery, SQLite (metadata.db / app.db / cwa.db), s6-overlay Docker image. Styling ships as static CSS: `cps/static/css/{style,main,cwa,caliBlur,caliBlur_override}.css`. UI work happens in templates + CSS; backend routes, forms, and JS behavior are preserved.

## Users

Primary user: a self-hosted homelab owner running Calibre-Web Automated on their own server (multivac) to manage a personal ebook library (~150 books, growing; the real library lives at `J:/mediarr/Books`). They browse, search, download, and read books; admin work (user management, settings, scheduled tasks, CWA automation config) happens on the same instance. Secondary users: household/guest readers with limited roles (read-only, upload, per-shelf visibility).

Situation: daily personal tool used from desktop and mobile browsers. Jobs: find a book fast, check reading progress, download/read on a device, manage library automation (ingest, conversions, metadata enforcement, duplicate resolution), administer users/settings. Power-user tool with admin surfaces; scanability and consistency outrank expression.

## Product Purpose

Calibre-Web Automated (CWA) is a fork of Calibre-Web that adds automated ebook processing: file ingest, format conversion, metadata enforcement, duplicate detection, magic shelves (rule-based dynamic shelves), AI metadata review, EPUB fixing, and stats. Purpose: turn a Calibre library into a self-serve reading portal plus an automation control plane, in one self-hosted web app. Success = the owner can browse/read and trust the automation to keep metadata and formats consistent.

## Positioning

The automation layer is the meaningfully different mechanism: not just a catalog front-end over Calibre (that is stock Calibre-Web), but a library that processes, fixes, enforces metadata, and reports on itself — ingest-to-shelf pipeline with audit stats, plus magic shelves computed from rules. Neighboring self-hosted readers (Kavita, Jellyfin, Ubooquity) don't do Calibre metadata enforcement or conversion automation.

## Operating Context

- Runs in Docker on Windows homelab server; live instance at `localhost:8083`, dev instance at `localhost:8084` (binds repo `cps/` for live template/CSS iteration).
- Library at `J:/mediarr/Books` (metadata.db + book folders); config/DBs in `appdata/calibre-web-automated/` (live) and `appdata/cwa-dev/` (disposable dev config).
- S6 services: Flask app, ingest file-watcher, metadata-change detector, auto-zipper, auto-library. Filesystem locks + status files.
- Three SQLite DBs: `metadata.db` (Calibre library), `app.db` (Flask users/settings), `cwa.db` (stats/settings/audit). WAL mode on local disks; bind-mount SQLite is fragile (host-side writes while container holds WAL corrupt access — learned this session).
- Themes: `g.current_theme` hard-forced to 1 (caliBlur glassmorphism dark theme); theme switcher disabled until v5.0.0. `g.current_theme == 0` branches still exist in templates (legacy Bootstrap dark).
- i18n: ~110 locales; all user-facing strings via `_()` / Babel; UI work must not break translations.
- Roles: admin (524287), user (2), Guest; per-element visibility in sidebar; anonymous browsing option.

## Capabilities and Constraints

- Templates (Jinja2, ~70 files in `cps/templates/`): layout.html (shell), index.html (book grid), detail.html (book page), book_table.html, admin.html, cwa_settings.html (102KB — largest), cwa_library_stats.html, duplicates.html, user_table/user_edit, config_edit, search, shelves, readers (readpdf/readtxt/readcbr/listenmp3), login/register, error pages, OPDS feeds.
- UI libraries: Bootstrap 3 (navbar/panels/grid/modals), glyphicons (228 on home page), bootstrap-table, bootstrap-select, x-editable (inline editing), caliBlur.js (blur theme behaviors), jQuery + intention.js (responsive nav).
- Constraints: preserve every route/form/JS behavior; server-rendered (no framework migration); CSS is the main lever — tokens + component restyle + template class cleanup; must remain functional with all three DBs; i18n strings preserved; no new build toolchain (static CSS + Jinja only).
- Terminology: magic shelves, CWA stats, ingest, enforcement, epub fixer, duplicate groups, KOReader/Kobo sync, OPDS.

## Brand Commitments

Name "Calibre-Web Automated" (title shows "Calibre-Web Automated | …"); instance name configurable (default "Calibre-Web Automated"). Orange accent historically (`#cc7b19` / `#f9be03` primary) on dark glassmorphism; fork of Calibre-Web (GPL-3.0). User-directed direction for this redesign: "modern library-catalog dark UI" — restrained neutrals, one accent, tight typography, cover-forward grids, clean data tables; full backlog execution; functionality preserved. No new brand claims or copy changes unless the copy itself is a UX bug.

## Evidence on Hand

- Live screenshots captured (`.impeccable/review/*.png`): home, book detail, admin, cwa-settings, login, mobile home, search, stats.
- DOM metrics extracted via browser: colors (body `rgb(71,71,71)` dark gray, navbar `rgba(0,0,0,.6)`, primary `#f9be03`), fonts (Open Sans family + Glyphicons Halflings + plex-icons-new), 93 inline styles on home, 228 glyphicons, emoji in admin headings (`Users 👤`, `Email Server Settings 📬`), 28px admin h2.
- Detector run (`detect.mjs --json cps/templates`): 20 findings — 14 side-tab accent borders (config_edit, cwa_settings, cwa_library_stats, cwa_user_activity, etc.), 4 overused fonts (Arial/Open Sans), bounce-easing, broken image. Regex-mode undercount (parser modules unavailable).
- Real library: 149 books at `J:/mediarr/Books`; fixtures in `empty_library/`.
- No customer logos/testimonials; no DESIGN.md; no prior design-system docs.

## Product Principles

1. Operate mode: scanability and consistency outrank expression; the tool disappears into the task.
2. One coherent design system applied to every surface — no per-page one-off styles.
3. Dark-first catalog UI with restrained neutrals and a single accent; books/cover art are the color.
4. Preserve all functionality, routes, and i18n; visual changes only, verified in browser.
5. Replace, don't polish: the incumbent Bootstrap-3 glassmorphism world is evidence, not authority.

## Accessibility & Inclusion

No product-specific accessibility requirement documented; the redesign must meet WCAG AA on the shipped surfaces (contrast ≥4.5:1 for text, visible focus, keyboard-navigable nav, semantic headings, reduced-motion respect). Self-hosted tool used by a small household — no established special needs, but a11y is treated as a quality floor.
