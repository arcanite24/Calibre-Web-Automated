# Fast, AI-assisted metadata search

> Batch library-wide verification and enrichment (audit runs, review queue,
> auto-apply) is a separate feature documented in
> `AI_METADATA_AUDIT_PLAN.md`; this document covers the interactive
> per-book metadata modal.

The interactive metadata modal uses a deadline-bound search service rather than
waiting for every installed metadata provider. Provider calls run concurrently,
results are cached, deduplicated by ISBN or normalized title/author, ranked
against the current book context, and capped before they reach the browser.

The default provider hierarchy is:

1. Hardcover
2. Open Library
3. Google Books

Users can still change providers in the modal and administrators can change the
global hierarchy. `CWA_METADATA_SEARCH_MAX_PROVIDERS` bounds fan-out even when a
user enables many providers.

## AI assistance

If enabled, the edit page can infer likely bibliographic fields and stronger
provider queries from a bounded excerpt. Supported formats are EPUB, KEPUB, and
PDF. Extraction reads at most the first five/last three EPUB spine documents or
the first three/last two PDF pages, with strict byte and character limits.

The OpenRouter request uses strict JSON Schema output, denies data collection,
requires a zero-data-retention endpoint, and disables the model's optional
reasoning mode so the token budget is spent on the small structured result.
Raw excerpts and raw model responses are never logged or
stored. AI output is only a candidate in the existing metadata picker: the user
must review fields and click **Apply**. A missing key, unsupported file, timeout,
or model error falls back to the normal provider search.

Configuration:

| Variable | Default | Purpose |
| --- | --- | --- |
| `CWA_METADATA_AI_ENABLED` | `false` | Master switch for excerpt extraction and OpenRouter calls |
| `OPENROUTER_API_KEY` | unset | OpenRouter credential; inject from a secret store |
| `OPENROUTER_METADATA_MODEL` | `deepseek/deepseek-v4-flash-0731` | Structured-output model |
| `CWA_METADATA_AI_TIMEOUT_SECONDS` | `12` | OpenRouter hard wall-clock deadline |
| `CWA_METADATA_SEARCH_DEADLINE_SECONDS` | `6` | Total provider wait deadline |
| `CWA_METADATA_SEARCH_MAX_PROVIDERS` | `4` | Maximum active providers per request |
| `CWA_METADATA_SEARCH_MAX_RESULTS` | `30` | Maximum ranked results |
| `CWA_METADATA_SEARCH_WORKERS` | `8` | Shared provider worker pool size |
| `CWA_METADATA_SETTINGS_CACHE_SECONDS` | `30` | CWA provider-settings cache TTL |

Tests live in `tests/unit/test_metadata_ai.py`,
`tests/unit/test_metadata_search_service.py`, and
`tests/unit/test_openlibrary_provider.py`.

OpenRouter inference runs in a short-lived worker process. The parent terminates
that worker at `CWA_METADATA_AI_TIMEOUT_SECONDS`, providing a true wall-clock
deadline even when an HTTP stack or remote endpoint keeps a socket active.
