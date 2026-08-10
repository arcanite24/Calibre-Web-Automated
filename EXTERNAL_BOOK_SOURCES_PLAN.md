# External Book Sources and Acquisition Plan

Status: implemented for the initial ePubLibre/aria2 release on 2026-08-09

Initial source: [ePubLibre](https://epublibre.org/)

Implementation lives in `cps/external_sources/`, with the source-extension
guide in `EXTERNAL_SOURCE_ADAPTERS.md`. The first deployment uses the optional
environment-based kill switch and limits described there. Future sources and
transports remain additive work under the contracts in this plan.

## 1. Goal

Add an optional, source-agnostic acquisition workflow to Calibre-Web Automated (CWA):

1. Search the local Calibre library and one or more enabled external sources from the CWA interface.
2. Show normalized external results alongside clear source, format, language, and availability information.
3. Let an authorized user select a result and explicitly request acquisition.
4. Resolve the source result into a supported acquisition method, initially a magnet URI.
5. Download into an isolated staging area through a small transport service.
6. Validate the completed files and hand accepted books to CWA's existing ingest pipeline.
7. Track progress, errors, cancellation, and the final library result in the CWA interface.

The design must allow future sources and transports without adding source-specific logic to search pages, job handling, or library ingestion.

## 2. Guardrails

- Only acquire material the user is legally permitted to download and retain.
- Do not bypass authentication, paywalls, DRM, CAPTCHAs, access controls, or source rate limits.
- A source adapter must follow the source's terms, published API guidance, and robots policy where applicable.
- External acquisition is disabled by default and restricted to a dedicated permission. Anonymous and ordinary friend accounts must not receive it automatically.
- Every result and job must display its source. CWA must not imply that externally listed books are already part of the local library.
- No downloader RPC, control UI, or listening port should be exposed publicly. Public access remains only through CWA's authenticated interface and the existing reverse proxy.
- Source HTML, metadata, filenames, torrent metadata, and downloaded files are untrusted input.

## 3. Scope

### In scope for the first release

- A new external-source search mode in the CWA web interface.
- Selecting one or more configured sources per search.
- A stable adapter contract and registry.
- An ePubLibre adapter using its public catalog and book-detail pages.
- Magnet acquisition through a thin, separately isolated torrent client.
- Persistent acquisition jobs with progress, cancellation, retry, and useful errors.
- EPUB validation, duplicate checks, staging, and delivery to `/cwa-book-ingest`.
- Administrator settings for sources, limits, retention, and downloader connectivity.
- Unit, contract, integration, and end-to-end tests.

### Deferred

- Automatic background acquisition based on wishlists or monitored authors.
- Bulk unattended downloading.
- Browser automation or CAPTCHA handling.
- Private tracker support.
- Remote downloader management from the public internet.
- Automatic source credential collection.
- DRM removal or format protection circumvention.

## 4. User experience

### Search

Keep local-library search fast and authoritative. Add a clearly labeled external search surface rather than silently sending every normal search to third parties.

The external search form contains:

- Query text.
- Source selectors, initialized from the user's last choice or administrator defaults.
- Optional common filters such as language and format.
- A search button and a visible notice that enabled sources will receive the query.

Results are grouped or filterable by source and show:

- Cover, title, authors, language, publication year, format, and source.
- Source availability and adapter warnings.
- Whether CWA detects a likely local duplicate.
- One explicit `Add to library` action for authorized users.
- A link to the canonical source detail page.

Search failures are partial: one unavailable source must not discard successful results from other sources. The UI should name the failed source and allow retry.

### Acquisition

After selection, show a confirmation containing the source, title, format, expected files when known, and a legal-use reminder. On confirmation, create a job and return immediately.

The job page or task drawer shows:

- `Queued`, `resolving`, `fetching metadata`, `downloading`, `validating`, `staged`, `ingesting`, `imported`, `failed`, or `cancelled`.
- Bytes, percentage, peers, and estimated completion when the transport provides them.
- A safe error message with a retry action.
- The final CWA book link after import.

## 5. Architecture

```text
CWA external-search UI/API
          |
          v
Source registry -> enabled source adapters -> normalized SearchResult records
          |
          v
Acquisition service -> persistent AcquisitionJob state machine
          |
          v
Transport registry -> torrent RPC sidecar / future HTTP or OPDS transport
          |
          v
Isolated download staging -> validation/quarantine -> atomic handoff
          |
          v
Existing /cwa-book-ingest pipeline -> Calibre library -> final job link
```

Maintain three strict boundaries:

1. **Source adapters** discover books and resolve an item into an acquisition descriptor.
2. **Transports** fetch bytes but know nothing about Calibre or source HTML.
3. **Ingestion orchestration** validates completed output and invokes the existing CWA ingest path.

This separation prevents a future source from requiring changes to the torrent client or a future HTTP transport from requiring changes to search rendering.

## 6. Source adapter contract

Create a package such as `cps/external_sources/` with a registry and one module per source.

Conceptual interface:

```python
class SourceAdapter(Protocol):
    descriptor: SourceDescriptor

    def health_check(self) -> SourceHealth: ...
    def search(self, request: SearchRequest) -> SearchPage: ...
    def get_item(self, source_item_id: str) -> SourceItem: ...
    def resolve(self, source_item_id: str) -> AcquisitionDescriptor: ...
```

`SourceDescriptor` includes:

- Stable ID and display name.
- Adapter version.
- Capabilities: search, pagination, detail lookup, covers, magnet, direct HTTP, or OPDS.
- Supported configuration fields, without secret values.
- Default request timeout and rate limit.
- Whether the adapter requires authentication.

`SearchResult` includes:

- Source ID and stable source item ID.
- Canonical detail URL.
- Title, contributors with roles, language, description, publication date/year, tags, series, cover URL, and available formats.
- Availability and revision information.
- Optional identifiers such as ISBN.
- A normalized comparison key used only to flag possible local duplicates.

`AcquisitionDescriptor` is a tagged type. Initial variants:

- `MagnetAcquisition(uri, expected_format, expected_name, expected_size?)`
- Future `HttpAcquisition(url, headers_ref?, checksum?, expected_format?)`
- Future `OpdsAcquisition(entry_id, acquisition_url, media_type)`

Adapters return data; they never start downloads, write to the ingest directory, or mutate the Calibre database.

## 7. ePubLibre adapter

The first adapter proves the contract without defining it.

Public behavior observed on 2026-08-09:

- The catalog search form submits a CSRF-protected `POST` to `/catalogo/index` with the query in `bus`.
- Search results link to stable detail pages shaped like `/libro/detalle/<id>`.
- A public detail page exposes structured book metadata, availability, revision, and a `magnet:` acquisition link for an available title.
- No login is required for the public detail and magnet flow currently observed. The adapter must fail closed if this changes; it must not automate login or access requests.

Implementation rules:

- Use a dedicated `requests.Session` with a descriptive user agent, bounded connect/read timeouts, conservative retries, and a source-specific rate limiter.
- Fetch the search page first to obtain its CSRF token, then submit the catalog query in the same session.
- Parse semantic labels and canonical URLs rather than depending on presentation order or CSS classes where possible.
- Treat the numeric detail ID as the source item ID.
- Resolve the magnet only when the user creates an acquisition job, so stale search results do not enqueue obsolete links.
- Accept only `https://epublibre.org` and `https://www.epublibre.org` navigation targets, and only `magnet:` acquisition output from this adapter.
- Normalize Unicode for comparison while retaining the source's original display strings.
- Store parser fixtures with secrets and live tokens removed. Contract tests should detect site changes without repeatedly exercising the live site.
- Add a kill switch so an administrator can disable the adapter immediately without rebuilding CWA.

Site-specific selectors, request fields, and parsing helpers remain entirely inside the adapter.

## 8. Torrent transport

### Recommended first implementation: aria2 sidecar

Run `aria2c` as a separate Compose service and communicate through its JSON-RPC interface on the internal Docker network. This keeps BitTorrent lifecycle and dependencies outside the Flask process while remaining much smaller than a full downloader application.

Required deployment properties:

- No host-published RPC or web UI port.
- RPC authenticated with a secret stored under the existing ignored secrets directory.
- A dedicated, size-bounded staging mount shared with CWA; never download directly into the Calibre library or ingest directory.
- A configurable inbound peer port exposed only where intentionally required, documented before deployment.
- Configurable DHT, peer-exchange, upload, seed-time/ratio, bandwidth, concurrency, and disk-space limits.
- Logs must redact RPC secrets and full magnet URIs because magnet parameters may contain tracker or source details.
- Run as a non-root UID/GID compatible with the shared staging directory, with dropped capabilities and `no-new-privileges` where supported.

The CWA transport adapter owns only a small set of operations:

- Submit an acquisition descriptor.
- Retrieve metadata and the proposed file list.
- Select permitted files.
- Poll status and progress.
- Pause, resume, cancel, and remove a job.
- Remove transport state after terminal retention expires.

For magnet jobs, fetch torrent metadata first, inspect the file list, reject unsafe or unexpected payloads, and then download only allowed book files. Do not treat a completed torrent as trusted merely because aria2 reports success.

Keep the transport registry generic so a future deployment may use another JSON-RPC/REST client or an in-process implementation without changing acquisition jobs.

## 9. Job persistence and state machine

Persist jobs in CWA's application database through a migration rather than in Flask memory or aria2 alone.

Suggested fields:

- Job UUID, creating user ID, source ID, source item ID, and adapter version.
- Canonical source URL and a snapshot of display metadata.
- Acquisition type and an encrypted or redacted acquisition reference.
- Transport name and opaque transport job ID.
- State, progress, timestamps, retry count, and cancellation flag.
- Staging path relative to the configured root; never persist arbitrary absolute paths from a source.
- Validation result, ingest correlation ID, final Calibre book ID, and safe error code/message.

State transitions must be explicit, transactional, and idempotent:

```text
queued -> resolving -> fetching_metadata -> downloading -> validating
       -> staged -> ingesting -> imported

Any active state -> cancelling -> cancelled
Any active state -> failed -> queued (manual retry)
validating -> quarantined
```

On CWA restart, reconcile non-terminal jobs with the transport. Unknown or missing transport jobs become recoverable failures; completed files are revalidated before handoff.

Use the existing CWA worker/task patterns for orchestration and UI status, but keep long-running byte transfer in the sidecar.

## 10. Validation and ingest handoff

Downloads finish in a per-job directory under a dedicated staging root.

Before ingest:

1. Resolve every path and prove it remains under the job directory.
2. Reject symlinks, devices, hidden executables, traversal paths, and unexpected nested archives.
3. Apply configurable total-size, file-count, and individual-file limits.
4. Permit only configured book extensions; begin with EPUB.
5. Validate MIME and container structure, not only the filename extension.
6. For EPUB, verify it is a readable ZIP with the required EPUB container metadata and bounded decompression characteristics.
7. Compute SHA-256 and record it for idempotency and auditing.
8. Compare identifiers and normalized metadata against the library; require a user decision when duplicate handling is ambiguous.
9. Copy or move the accepted file atomically into `/cwa-book-ingest` with a sanitized collision-resistant filename.
10. Correlate the ingest result back to the acquisition job without writing directly to `metadata.db`.

Rejected output moves to a size- and time-bounded quarantine inaccessible from the public web application. Administrators can inspect metadata and delete it; the UI must not serve arbitrary quarantined files.

## 11. API and authorization

Add a dedicated blueprint, for example `external_sources`, with CSRF protection and existing CWA authentication conventions.

Suggested endpoints:

- `GET /external-sources` — UI and enabled source descriptors.
- `POST /api/external-sources/search` — normalized multi-source search.
- `GET /api/external-sources/<source>/<item>` — refreshed item detail.
- `POST /api/acquisitions` — confirm and enqueue one item.
- `GET /api/acquisitions` and `GET /api/acquisitions/<uuid>` — list/status.
- `POST /api/acquisitions/<uuid>/cancel` — cancel.
- `POST /api/acquisitions/<uuid>/retry` — manual retry.

Add permissions separate from ordinary book download/upload permissions:

- Search external sources.
- Acquire from external sources.
- Administer adapters and transports.

Enforce permissions on the server for every endpoint. Apply per-user and global rate limits to search and acquisition creation.

## 12. Configuration

Administrator settings should cover:

- Global enable/disable.
- Enabled source adapters and their order.
- Per-source timeouts, rate limits, and optional configuration.
- Allowed acquisition types and file formats.
- Maximum concurrent searches and downloads.
- Maximum job, file, and staging sizes.
- Duplicate policy: reject, ask, or pass to existing ingest behavior.
- Seeding/upload policy and bandwidth limits.
- Terminal job and staging retention.
- Transport endpoint and a reference to its secret, never the displayed secret value.

Environment variables provide safe deployment defaults; application database settings provide administrator-controlled values. Secrets remain in ignored secret files or the established secret store.

## 13. Observability

- Structured logs include job UUID, source ID, adapter version, state transition, and safe error code.
- Never log credentials, cookies, CSRF tokens, complete magnet URIs, RPC secrets, or downloaded content.
- Metrics include source latency/error rate, active jobs, transfer progress, validation failures, ingest success, and staging usage.
- Add a source-health panel and downloader-health panel to administrator status.
- Record an audit event for search, job creation, cancellation, validation rejection, and successful import.

## 14. Testing strategy

### Unit tests

- Adapter normalization and parser fixtures.
- URL allowlists and redirect handling.
- Acquisition descriptor validation.
- State transitions and idempotency.
- Filename/path sanitization, EPUB validation, size limits, and duplicate matching.
- Permission and rate-limit enforcement.

### Contract tests

- A generic adapter suite that every source adapter must pass.
- A generic transport suite implemented against a fake transport.
- Recorded ePubLibre HTML fixtures for search, empty results, detail, unavailable item, malformed page, and missing magnet.

### Integration tests

- A local fake source server; CI must not depend on ePubLibre availability.
- aria2 test service with a small, redistributable fixture torrent created for the test suite.
- Restart/reconciliation, cancellation, timeout, low-disk, bad file list, hash duplication, quarantine, and successful ingest cases.

### End-to-end tests

- Authorized user searches a selected fake source, acquires a public-domain fixture, watches progress, and reaches the imported CWA book.
- Unauthorized and anonymous users cannot see or invoke acquisition actions.
- A source outage returns partial results and does not affect local-library search.

Live ePubLibre smoke tests must be opt-in, low-rate, read-only until a developer explicitly confirms acquisition testing with legally permitted content.

## 15. Delivery phases

### Phase 0: decisions and threat model

- Confirm lawful-use policy, permissions, retention, seeding behavior, resource limits, and networking.
- Record the ingress/network changes in the homelab documentation before deploying the torrent sidecar.
- Decide database migration and worker integration conventions with upstream CWA patterns.

### Phase 1: source framework and search-only UI

- Implement normalized models, registry, configuration, permissions, and the external search blueprint.
- Implement the ePubLibre adapter and fixture-driven tests.
- Ship search and source-detail links with acquisition disabled.

Exit criterion: source failure cannot affect local search; no download path exists yet.

### Phase 2: jobs and fake transport

- Add the acquisition tables, state machine, task UI, authorization, and fake transport.
- Implement validation, quarantine, and an ingest handoff using redistributable test EPUBs.

Exit criterion: the entire workflow passes without real network downloads.

### Phase 3: aria2 sidecar and magnet transport

- Add the hardened sidecar, internal RPC authentication, staging volume, resource limits, reconciliation, and magnet metadata inspection.
- Update Compose and homelab domain/ingress documentation where required.

Exit criterion: an opt-in public-domain fixture torrent imports successfully and an unsafe torrent is rejected.

### Phase 4: ePubLibre acquisition

- Enable magnet resolution behind an administrator feature flag.
- Perform a low-rate smoke test with content the user is permitted to acquire.
- Verify cancellation, restart recovery, duplicate behavior, cleanup, and CWA backup/restore.

Exit criterion: one confirmed job reaches the correct library record and leaves no uncontrolled staging data.

### Phase 5: hardening and additional sources

- Stabilize adapter documentation and a source-development template.
- Add health metrics, administrative diagnostics, and compatibility tests.
- Add future adapters only through the published contract.

## 16. Definition of done for a new source

A future source is complete only when it has:

- A unique adapter ID, capability descriptor, and administrator kill switch.
- Documented legal/access assumptions and no control-bypass behavior.
- Search, detail, normalization, timeouts, rate limiting, and URL allowlists.
- Fixture-based parser tests and the generic adapter contract suite.
- Safe acquisition descriptors handled by an existing transport, or a separately reviewed transport addition.
- Clear partial-failure behavior and user-visible source attribution.
- No direct access to the Calibre database, ingest implementation, or downloader RPC.

## 17. Initial implementation backlog

- [ ] Approve Phase 0 decisions and threat model.
- [ ] Define normalized source and acquisition models.
- [ ] Add database migrations for source settings and acquisition jobs.
- [ ] Add adapter registry and generic contract tests.
- [ ] Add external-search blueprint, permission checks, and UI.
- [ ] Implement ePubLibre search/detail parsing with recorded fixtures.
- [ ] Implement fake transport and the complete job state machine.
- [ ] Implement staging validation, quarantine, duplicate checks, and ingest correlation.
- [ ] Add hardened aria2 Compose service and torrent transport adapter.
- [ ] Add restart reconciliation, cleanup, metrics, and audit events.
- [ ] Complete opt-in public-domain end-to-end verification.
- [ ] Document the adapter authoring template for future sources.
