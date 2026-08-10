# External source adapters

Calibre-Web Automated can optionally search external catalogs and acquire a
user-selected book through an isolated transport. This feature is for material
the user is legally permitted to download and retain. It does not automate
login, CAPTCHA solving, DRM removal, paywall bypass, or access-control bypass.

## Architecture

The feature keeps three independent boundaries:

1. `SourceAdapter` discovers and normalizes catalog records, then resolves a
   selected stable item ID to an `AcquisitionDescriptor`.
2. `AcquisitionTransport` fetches untrusted bytes into a per-job staging path.
3. `AcquisitionWorker` validates the result and hands it to CWA's existing
   ingest watcher with a correlation sidecar.

Source code is under `cps/external_sources/`. Source adapters never write to
the library or ingest directory, and transports never parse source HTML or
modify Calibre metadata.

## Adding a source

Create one module containing a `SourceAdapter` implementation with a stable,
lowercase descriptor ID. Implement:

- `health_check()` with a bounded, non-mutating request.
- `search(SearchRequest)` returning a normalized `SearchPage`.
- `get_item(source_item_id)` returning one normalized `SearchResult`.
- `resolve(source_item_id)` returning an acquisition descriptor only after the
  user has explicitly created an acquisition job.

Keep all source URLs, selectors, request fields, rate limits, and parser details
inside that module. Allowlist navigation hosts and output schemes. Use bounded
connect/read timeouts, conservative retry behavior, and a descriptive user
agent. Return safe error codes; never expose upstream response bodies, tokens,
cookies, magnet URIs, or filesystem paths to logs or the browser.

Register the adapter in `initialize_source_registry()` in `routes.py`. Its
enabled state must come from configuration so administrators retain a kill
switch. Add its ID to the comma-separated `CWA_EXTERNAL_SOURCE_IDS` value only
after contract and live search checks pass.

Add sanitized parser fixtures and tests covering normal results, no results,
changed/missing fields, disabled registration, unsafe URLs, rate limiting, and
source failure isolation. A live smoke test may search the public catalog but
must not acquire a book merely to test the adapter.

## Permissions and configuration

Two independent role bits are available in user and group administration:

- `External source search` allows catalog queries and item details.
- `External source acquisition` allows job creation, cancellation, and retry.

Administrators implicitly retain both roles. Non-admin users can see only jobs
they created. Anonymous users are redirected to login, and callers without the
appropriate role receive HTTP 403.

Runtime controls:

```text
CWA_EXTERNAL_SOURCE_IDS=epublibre
CWA_EXTERNAL_WORKER_ENABLED=true
ARIA2_RPC_URL=http://aria2:6800/jsonrpc
ARIA2_RPC_SECRET=<URL-safe secret of at least 32 characters>
CWA_EXTERNAL_STAGING_ROOT=/external-downloads/jobs
CWA_EXTERNAL_QUARANTINE_ROOT=/external-downloads/quarantine
CWA_INGEST_ROOT=/cwa-book-ingest
CWA_EXTERNAL_MAX_JOB_BYTES=262144000
CWA_EXTERNAL_MAX_FILE_BYTES=209715200
CWA_EXTERNAL_MAX_FILE_COUNT=10
CWA_EXTERNAL_MAX_EPUB_UNCOMPRESSED_BYTES=524288000
CWA_EXTERNAL_MAX_EPUB_RATIO=100
CWA_EXTERNAL_SEED_TIME=0
```

Disable acquisition immediately by setting `CWA_EXTERNAL_WORKER_ENABLED=false`.
Remove a source ID from `CWA_EXTERNAL_SOURCE_IDS` to disable its search and
resolution. Existing terminal job history remains available for audit.

## Job and data safety

The `cwa_acquisition_jobs` table stores normalized metadata and an opaque aria2
GID. It deliberately does not store magnet URIs or the RPC secret. State
transitions are explicit and transactional. Active jobs can be cancelled;
failed, quarantined, and cancelled jobs can be manually retried.

Torrent metadata must describe exactly one EPUB and no other files. The staging
validator rejects path escapes, symlinks, special files, excessive sizes/counts,
unsafe ZIP members, malformed EPUB containers, and unsafe compression ratios.
Accepted content receives a SHA-256 digest. Matching previously imported hashes
are rejected before ingest. Failed transport data is removed; unsafe completed
data is quarantined and is never served by CWA.

## Tests

Focused unit tests live in `tests/unit/test_external_*.py`. The lawful real
torrent harness is `tests/integration/external_acquisition_e2e.py`; it generates
its own minimal EPUB and torrent, uses a tracker on the private Docker network,
and writes its handoff to a test directory rather than the real library.

The harness must run with the same UID/GID as CWA and aria2 so shared-volume
permissions are part of the test. A passing run prints a JSON object containing
`"state": "ingesting"` and `"sha256_verified": true`.
