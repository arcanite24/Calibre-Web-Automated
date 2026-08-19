# AI Library Metadata Audit & Enrichment (feature/ai-metadata-search)

## Summary
Batch metadata audit and enrichment for the whole library with AI at every
step: verification of current metadata against each book's content,
generation of provider search queries, candidate selection with per-field
confidence, gated auto-apply through `calibredb set_metadata`, a human review
queue for ambiguous cases, per-run findings reports, resume cursor, recurring
and one-off scheduling, and WAL-consistent metadata.db backups before any
write. Deterministic rule-based fallback when AI is unavailable.

Design: `AI_METADATA_AUDIT_PLAN.md` (two adversarial review rounds; 64
findings resolved).

## New surface
- Admin page "AI Metadata Audit" (`/cwa-ai-metadata-audit`): scope (all /
  shelf / IDs), mode (audit only / fill missing / update), batch cap, live
  progress with phase indicator, run history, per-run findings, review queue
  with atomic accept/reject/skip and staleness guard, +5m/+15m scheduling,
  stale-run recovery.
- 13 new `cwa_settings` columns (enabled, mode, confidence thresholds, batch
  size, rate limit, verify flags, max AI calls, schedule).
- 4 new cwa.db tables: `cwa_metadata_audit_runs` (atomic single-run claim via
  partial unique index, heartbeat, cursor, backup/log paths),
  `cwa_metadata_audit_findings` (per-book before/after),
  `cwa_ai_metadata_review_queue` (unique pending per book),
  `cwa_ai_verdict_cache` (persistent AI verdict reuse).
- `OpenRouterMetadataClient.complete()`: generic structured-output pass with
  shared privacy/routing payload block, pass-aware cache keys, per-call
  timeout, model override (`CWA_METADATA_AUDIT_MODEL`).
- Worker retry/backoff on 429/5xx honoring Retry-After; per-status outcomes
  surfaced to run stats.
- Prompt-injection hardening: untrusted excerpt delimiters + framing +
  engine-side post-validation (values must match the chosen provider record,
  ISBN checksums, rating scale conversion, ISO dates).

## Env vars
`CWA_METADATA_AUDIT_MODEL`, `CWA_METADATA_AUDIT_TIMEOUT_SECONDS` (default 30),
`CWA_METADATA_AUDIT_STALE_RUN_MINUTES` (default 30). Master switches:
`CWA_METADATA_AI_ENABLED` + `ai_metadata_audit_enabled`.

## Tests
`tests/unit/test_ai_metadata_audit.py` (35 cases: prompts, validation,
decision truth table, calibredb args, CWA_DB helpers incl. atomic claim and
review dedupe, client privacy block per pass, worker status parsing).
