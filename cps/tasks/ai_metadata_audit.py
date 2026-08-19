# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""Batch AI metadata audit and enrichment task.

Design contract: AI_METADATA_AUDIT_PLAN.md §5.3, §5.4, §9.
- Reads metadata through a refreshed Calibre session (never write transactions
  on the shared StaticPool connection).
- Writes metadata exclusively through `calibredb set_metadata` subprocesses.
- Bookkeeping exclusively in cwa.db via CWA_DB helpers (own connection).
- Atomic single-run claim via the partial unique index on status='running'.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from flask_babel import lazy_gettext as N_

from cps import config, constants, db, logger, ub
from cps.ai_metadata_audit import (
    Decision,
    VerdictCache,
    apply_args,
    audit_locale,
    build_provider_calls,
    core_fields_missing,
    current_metadata_projection,
    decide,
    excerpt_digest_prefix,
    generic_cover,
    is_orphan_sparse,
    merge_identifications,
    metadata_fingerprint,
    rule_based_audit,
    run_identify_text,
    run_identify_vision,
    run_select,
    run_verify,
    run_verify_applied,
    serialize_provider_records,
    validate_field_updates,
)
from cps.ai_metadata_audit.cover import extract_embedded_cover
from cps.metadata_ai import MetadataAIUnavailable, OpenRouterCallError, extract_book_excerpt
from cps.metadata_search_service import MetadataSearchService
from cps.services.worker import (
    STAT_CANCELLED,
    STAT_ENDED,
    STAT_FAIL,
    STAT_FINISH_SUCCESS,
    CalibreTask,
)
from cps.ub import init_db_thread

if '/app/calibre-web-automated/scripts/' not in sys.path:
    sys.path.insert(1, '/app/calibre-web-automated/scripts/')
from cwa_db import CWA_DB  # noqa: E402

log = logger.create()

RUN_LOG_DIR = "/config/ai-metadata-audit"
BACKUP_DIR = "/config/ai-metadata-audit-backups"
CHANGE_LOG_DIR = "/app/calibre-web-automated/metadata_change_logs"
MAX_BACKUPS_KEPT = 5
MAX_CONSECUTIVE_AI_ERRORS = 10
MAX_CONSECUTIVE_APPLY_ERRORS = 5
APPLY_LOCKED_RETRIES = 3

FIELD_MASK_KEYS = {
    "title": "auto_metadata_update_title",
    "authors": "auto_metadata_update_authors",
    "description": "auto_metadata_update_description",
    "publisher": "auto_metadata_update_publisher",
    "tags": "auto_metadata_update_tags",
    "series": "auto_metadata_update_series",
    "rating": "auto_metadata_update_rating",
    "published_date": "auto_metadata_update_published_date",
    "identifiers": "auto_metadata_update_identifiers",
}


class TaskAIMetadataAudit(CalibreTask):
    """Audit and enrich library metadata with AI assistance."""

    def __init__(self, task_message=N_("AI Metadata Audit"), trigger_type="manual",
                 requested_by=None, scope=None, mode=None, batch_size=None,
                 resume_from_run_id=None):
        super(TaskAIMetadataAudit, self).__init__(task_message)
        self.log = logger.create()
        self.trigger_type = trigger_type
        self.requested_by = requested_by
        self.scope = scope or "all"
        self.mode_override = mode
        self.batch_size_override = batch_size
        self.resume_from_run_id = resume_from_run_id

        self.calibre_db = db.CalibreDB(expire_on_commit=False, init=True)
        self.run_id = None
        self._cwa = None
        self._file_handler = None
        self._run_log_path = None
        self._backup_path = None
        self._ai_calls = 0
        self._ai_unavailable = False
        self._consecutive_ai_errors = 0
        self._consecutive_apply_errors = 0
        self.books_processed = 0
        self.books_ok = 0
        self.issues_found = 0
        self.auto_applied = 0
        self.queued_review = 0
        self.errors = 0

    # -- CalibreTask contract -------------------------------------------------

    @property
    def name(self):
        return str(N_("AI Metadata Audit"))

    @property
    def is_cancellable(self):
        return True

    def _handleSuccess(self):
        self.stat = STAT_FINISH_SUCCESS
        self.progress = 1.0

    def _handleError(self, error_message):
        self.stat = STAT_FAIL
        self.progress = 1.0
        self.error = error_message

    def _cancel_requested(self) -> bool:
        return self.stat in (STAT_CANCELLED, STAT_ENDED)

    def _sleep_with_cancel_check(self, total_seconds: float, step: float = 0.5) -> bool:
        end_time = time.time() + total_seconds
        while time.time() < end_time:
            if self._cancel_requested():
                return False
            time.sleep(min(step, max(0.0, end_time - time.time())))
        return True

    # -- Settings -------------------------------------------------------------

    def _settings(self) -> dict:
        if self._cwa is None:
            self._cwa = CWA_DB()
        return self._cwa.cwa_settings

    def _audit_enabled(self) -> bool:
        return bool(int(self._settings().get("ai_metadata_audit_enabled", 0) or 0))

    def _mode(self) -> str:
        if self.mode_override:
            return self.mode_override
        mode = str(self._settings().get("ai_metadata_audit_mode", "audit_only") or "audit_only")
        if mode not in ("audit_only", "fill_missing", "full"):
            return "audit_only"
        return mode

    def _batch_size(self) -> int:
        if self.batch_size_override is not None:
            return max(0, int(self.batch_size_override))
        try:
            return int(self._settings().get("ai_metadata_audit_batch_size", 100) or 0)
        except (TypeError, ValueError):
            return 100

    def _field_masks(self) -> dict:
        settings = self._settings()
        masks = {}
        for field, key in FIELD_MASK_KEYS.items():
            masks[field] = bool(int(settings.get(key, 1) or 1))
        return masks

    def _float_setting(self, key, default):
        try:
            return float(self._settings().get(key, default) or default)
        except (TypeError, ValueError):
            return float(default)

    # -- Run lifecycle --------------------------------------------------------

    def run(self, worker_thread):
        init_db_thread()
        self.calibre_db.ensure_session()
        self.log = logger.create()

        try:
            settings = self._settings()
            mode = self._mode()
            batch_size = self._batch_size()
            ai_enabled = bool(int(settings.get("ai_metadata_audit_enabled", 0) or 0))
            ai_available = ai_enabled and os.getenv("CWA_METADATA_AI_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")

            if not ai_enabled:
                self._handleError("AI Metadata Audit is disabled in settings")
                return

            # Reconcile stale runs, then claim atomically.
            stale_minutes = int(os.getenv("CWA_METADATA_AUDIT_STALE_RUN_MINUTES", "30") or 30)
            cwa = CWA_DB()
            try:
                cwa.audit_reconcile_stale_runs(stale_minutes)
            except Exception as exc:
                self.log.warning("Stale-run reconciliation failed: %s", exc)
            self.run_id, is_new = cwa.audit_claim_run(
                scope=self.scope, mode=mode, batch_size=batch_size,
                ai_enabled=int(ai_available), trigger_type=self.trigger_type,
                requested_by=self.requested_by, task_id=str(self.id),
            )
            if not is_new or self.run_id is None:
                self._handleError("Another AI Metadata Audit run is already active")
                return

            if self.resume_from_run_id is not None:
                try:
                    previous = cwa.audit_get_run(int(self.resume_from_run_id))
                    if previous is not None:
                        cursor = int(previous.get("cursor_book_id") or 0)
                        cwa.cur.execute(
                            "UPDATE cwa_metadata_audit_runs SET cursor_book_id=? WHERE id=?",
                            (cursor, int(self.run_id)),
                        )
                        cwa.con.commit()
                        self.log.info("Resuming from cursor %s (previous run %s)", cursor, self.resume_from_run_id)
                except Exception as exc:
                    self.log.warning("Could not resume cursor: %s", exc)

            self._open_run_log()
            try:
                cwa.audit_heartbeat(self.run_id, cursor_book_id=0)
            except Exception as exc:
                self.log.warning("Heartbeat write failed: %s", exc)

            self.log.info(
                "AI Metadata Audit run %s started: scope=%s mode=%s batch=%s ai=%s",
                self.run_id, self.scope, mode, batch_size, ai_available,
            )

            may_apply = mode in ("fill_missing", "full")
            if may_apply:
                self._create_backup()

            self._execute(mode, batch_size, ai_available, settings)

        except Exception as exc:
            self.log.error("Fatal error in AI Metadata Audit: %s", exc)
            self._finish_run(STAT_FAIL, error_message=str(exc)[:500])
        finally:
            self._close_run_log()
            try:
                self.calibre_db.session.close()
            except Exception:
                pass

    def _open_run_log(self):
        try:
            os.makedirs(RUN_LOG_DIR, exist_ok=True)
            self._run_log_path = os.path.join(RUN_LOG_DIR, "run-{}.log".format(self.run_id))
            handler = logging.FileHandler(self._run_log_path, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            self._file_handler = handler
            self.log.addHandler(handler)
            try:
                CWA_DB().audit_heartbeat(self.run_id, cursor_book_id=None)
                cwa = CWA_DB()
                cwa.cur.execute("UPDATE cwa_metadata_audit_runs SET log_path=? WHERE id=?", (self._run_log_path, int(self.run_id)))
                cwa.con.commit()
            except Exception:
                pass
        except Exception as exc:
            self.log.warning("Could not open run log: %s", exc)

    def _close_run_log(self):
        if self._file_handler is not None:
            try:
                self.log.removeHandler(self._file_handler)
                self._file_handler.close()
            except Exception:
                pass
            self._file_handler = None

    def _create_backup(self):
        """WAL-consistent metadata.db snapshot via the sqlite3 backup API."""
        try:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            library_root = Path(config.get_book_path()).resolve(strict=True)
            source_path = library_root / "metadata.db"
            backup_path = os.path.join(
                BACKUP_DIR,
                "metadata-{}-{}.db".format(self.run_id, datetime.now().strftime("%Y%m%d%H%M%S")),
            )
            source = sqlite3.connect(str(source_path))
            try:
                destination = sqlite3.connect(backup_path)
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            finally:
                source.close()
            self._backup_path = backup_path
            cwa = CWA_DB()
            cwa.cur.execute("UPDATE cwa_metadata_audit_runs SET backup_path=? WHERE id=?", (backup_path, int(self.run_id)))
            cwa.con.commit()
            self.log.info("metadata.db snapshot created at %s", backup_path)
        except Exception as exc:
            self.log.error("Backup creation failed: %s", exc)
            self._backup_path = None

    def _prune_backups(self):
        try:
            if not os.path.isdir(BACKUP_DIR):
                return
            backups = sorted(
                (os.path.join(BACKUP_DIR, name) for name in os.listdir(BACKUP_DIR) if name.startswith("metadata-") and name.endswith(".db")),
                key=lambda path: os.path.getmtime(path),
            )
            for old in backups[:-MAX_BACKUPS_KEPT]:
                try:
                    os.remove(old)
                except OSError:
                    pass
        except Exception as exc:
            self.log.warning("Backup pruning failed: %s", exc)

    # -- Main loop ------------------------------------------------------------

    def _execute(self, mode, batch_size, ai_available, settings):
        cwa = CWA_DB()
        try:
            books, total = self._candidates(batch_size)
        except Exception as exc:
            self.log.error("Candidate selection failed: %s", exc)
            self._finish_run(STAT_FAIL, error_message=str(exc)[:500])
            return

        if total == 0:
            self.log.info("No candidate books in scope '%s'", self.scope)
            self._finish_run(STAT_FINISH_SUCCESS)
            return

        self.log.info("Auditing %d candidate book(s), oldest first", total)
        rate_limit = self._float_setting("ai_metadata_audit_rate_limit_seconds", 2.0)
        verify_applied = bool(int(settings.get("ai_metadata_audit_verify_applied", 1) or 1))
        verify_complete = bool(int(settings.get("ai_metadata_audit_verify_complete_books", 1) or 1))
        include_cover = bool(int(settings.get("ai_metadata_audit_include_cover", 1) or 1))
        apply_threshold = self._float_setting("ai_metadata_audit_auto_apply_confidence", 0.90)
        review_threshold = self._float_setting("ai_metadata_audit_review_confidence", 0.70)
        review_threshold = min(review_threshold, apply_threshold)
        max_calls = int(settings.get("ai_metadata_audit_max_calls_per_run", 1500) or 1500)
        masks = self._field_masks()
        ai_timeout = float(os.getenv("CWA_METADATA_AUDIT_TIMEOUT_SECONDS", "30") or 30)
        cache = VerdictCache() if ai_available else None

        search_service = MetadataSearchService()
        provider_calls = build_provider_calls() if ai_available else []
        locale = audit_locale()
        static_cover = generic_cover()
        library_root = Path(config.get_book_path()).resolve(strict=True)

        for index, book in enumerate(books, start=1):
            if self._cancel_requested():
                self.log.info("Task cancelled by user")
                self._finish_run(STAT_CANCELLED)
                return
            if self._consecutive_ai_errors >= MAX_CONSECUTIVE_AI_ERRORS:
                self._finish_run(STAT_FAIL, error_message="Exceeded maximum consecutive AI errors ({})".format(MAX_CONSECUTIVE_AI_ERRORS))
                return
            if self._ai_calls >= max_calls:
                self._finish_run(STAT_FAIL, error_message="AI call budget exhausted ({} calls)".format(max_calls))
                return

            try:
                self._process_book(
                    book, mode, ai_available, verify_complete, verify_applied,
                    apply_threshold, review_threshold, masks, ai_timeout,
                    cache, search_service, provider_calls, locale, static_cover,
                    library_root, cwa, include_cover=include_cover,
                )
            except Exception as exc:
                self.log.error("Error processing book %s '%s': %s", book.id, getattr(book, "title", "?"), exc)
                self.errors += 1

            self.books_processed = index
            self.progress = index / total
            try:
                cwa.audit_heartbeat(
                    self.run_id, cursor_book_id=book.id,
                    books_processed=self.books_processed, books_ok=self.books_ok,
                    issues_found=self.issues_found, auto_applied=self.auto_applied,
                    queued_review=self.queued_review, errors=self.errors,
                    ai_calls=self._ai_calls, cancel_requested=int(self._cancel_requested()),
                )
            except Exception:
                pass

            if index < total and rate_limit > 0:
                if not self._sleep_with_cancel_check(rate_limit):
                    self.log.info("Task cancelled by user")
                    self._finish_run(STAT_CANCELLED)
                    return

        self.log.info(
            "Audit run %s complete: %d processed, %d ok, %d issues, %d applied, %d queued, %d errors, %d AI calls",
            self.run_id, self.books_processed, self.books_ok, self.issues_found,
            self.auto_applied, self.queued_review, self.errors, self._ai_calls,
        )
        self._finish_run(STAT_FINISH_SUCCESS)

    def _candidates(self, batch_size):
        """Resolve scope to a book list ordered by id ascending past the cursor."""
        session = self.calibre_db.session
        if self.scope.startswith("ids:"):
            ids = []
            for raw in self.scope[4:].split(","):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    ids.append(int(raw))
                except ValueError:
                    continue
            if not ids:
                return [], 0
            books = session.query(db.Books).filter(db.Books.id.in_(ids)).order_by(db.Books.id.asc()).all()
        elif self.scope.startswith("shelf:"):
            try:
                shelf_id = int(self.scope.split(":", 1)[1])
            except (ValueError, IndexError):
                return [], 0
            shelf_book_ids = [
                row[0] for row in ub.session.query(ub.BookShelf.book_id)
                .filter(ub.BookShelf.shelf == shelf_id).all()
            ]
            if not shelf_book_ids:
                return [], 0
            books = session.query(db.Books).filter(
                db.Books.id.in_(shelf_book_ids)
            ).order_by(db.Books.id.asc()).all()
        else:
            books = session.query(db.Books).order_by(db.Books.id.asc()).all()

        cursor = 0
        try:
            cursor = int(self._run_cursor() or 0)
        except Exception:
            cursor = 0
        books = [book for book in books if book.id > cursor]
        if batch_size and batch_size > 0:
            books = books[:batch_size]
        return books, len(books)

    def _run_cursor(self):
        try:
            row = CWA_DB().cur.execute(
                "SELECT cursor_book_id FROM cwa_metadata_audit_runs WHERE id=?", (int(self.run_id),)
            ).fetchone()
            return row[0] if row else 0
        except Exception:
            return 0

    # -- Per-book pipeline ----------------------------------------------------

    def _process_book(self, book, mode, ai_available, verify_complete, verify_applied,
                      apply_threshold, review_threshold, masks, ai_timeout,
                      cache, search_service, provider_calls, locale, static_cover,
                      library_root, cwa, include_cover=True):
        self.calibre_db.session.refresh(book)
        projection = current_metadata_projection(book)
        fingerprint = metadata_fingerprint(projection)
        book_id = int(book.id)
        title = str(book.title or "")[:500]
        author_str = ", ".join(str(author.name) for author in getattr(book, "authors", None) or [])[:500]

        book_file = self._book_file_path(book, library_root)
        excerpt = self._excerpt_for_book(book, library_root)
        digest_prefix = excerpt_digest_prefix(excerpt) if excerpt else ""
        missing_core = core_fields_missing(projection)

        # Orphan-sparse books (no title or no authors) cannot be searched
        # normally: identify the actual book from content first (text + vision
        # on the embedded cover), then run the normal fetch/select pipeline.
        identification = None
        identified_projection = projection
        if is_orphan_sparse(projection) and ai_available and excerpt is not None:
            cover_bytes = None
            if include_cover and book_file is not None:
                try:
                    cover_bytes = extract_embedded_cover(book_file)
                except Exception as exc:
                    self.log.debug("Cover extraction failed for book %s: %s", book_id, exc)
            identification = self._identify(excerpt, cover_bytes, projection, book_id,
                                            ai_timeout, cache, include_cover)
            if identification is None:
                self._record_outcome(
                    cwa, book_id, title, author_str, digest_prefix, projection, fingerprint,
                    [], [], [], 0, "", Decision("skipped", {}, "orphan — could not identify"),
                    {}, None, extra_verdict={"identification": "failed"},
                )
                return
            identified_projection = dict(projection)
            if identification.get("title"):
                identified_projection["title"] = identification["title"]
            if identification.get("authors"):
                identified_projection["authors"] = identification["authors"]
            if identification.get("identifiers"):
                identified_projection["identifiers"] = {
                    **(identified_projection.get("identifiers") or {}),
                    **identification["identifiers"],
                }
            title = str(identified_projection["title"])[:500]
            author_str = ", ".join(str(author) for author in identified_projection["authors"])[:500]

        issues, queries, _detected = self._verify(
            excerpt, projection, book_id, ai_available, verify_complete,
            missing_core, ai_timeout, cache,
        )
        if not issues and not missing_core:
            self.books_ok += 1
            cwa.audit_add_finding(
                self.run_id, book_id, title, author_str, "info", digest_prefix,
                json.dumps({"issues": [], "queries": queries}), 0, "", 1.0,
                "ok", "{}",
            )
            return

        self.issues_found += len(issues) if issues else len(missing_core)

        records = []
        fetch_queries = queries
        if identification and identification.get("queries"):
            fetch_queries = identification["queries"]
        if ai_available and (issues or missing_core or identification):
            try:
                records = self._fetch(fetch_queries, issues, search_service, provider_calls,
                                      locale, static_cover, identified_projection, book_id)
            except Exception as exc:
                self.log.warning("Provider fetch failed for book %s: %s", book_id, exc)
                records = []

        if not records:
            self._record_outcome(
                cwa, book_id, title, author_str, digest_prefix, projection, fingerprint,
                issues, fetch_queries, [], 0, "",
                Decision("skipped", {}, "no provider results"),
                {}, None, extra_verdict={"identification": identification},
            )
            return

        try:
            selection = self._select(excerpt, identified_projection, records, book_id, ai_available,
                                     ai_timeout, cache, identification=identification)
        except Exception as exc:
            self.log.warning("Selection failed for book %s: %s", book_id, exc)
            selection = self._deterministic_selection(records)

        best_index = int(selection.get("best_index") or 0)
        best_index = max(0, min(len(records) - 1, best_index))
        chosen = records[best_index]
        overall = float(selection.get("overall_confidence") or 0.0)
        apply_recommendation = bool(selection.get("apply"))
        field_updates = validate_field_updates(selection.get("field_updates") or [], chosen)
        per_field_conf = {
            str(update.get("field")): float(update.get("confidence") or 0.0)
            for update in (selection.get("field_updates") or [])
            if update and update.get("value") is not None
        }

        has_pending = self._has_pending_review(book_id)
        decision = decide(
            overall, apply_recommendation, field_updates, per_field_conf,
            mode, masks, projection, review_threshold, apply_threshold, has_pending,
        )

        # Sparse-books guard: a hallucinated identification must not auto-apply.
        # Auto-apply requires the chosen record to match the identified identity.
        if identification is not None and decision.action == "applied" and not self._identification_matches(identification, chosen):
            decision = Decision("queued", {}, "identification does not match chosen record")

        review_queue_id = None
        if decision.action == "queued":
            candidates_preview = serialize_provider_records(records, max_records=3)
            summary = self._summary_for_review(selection, chosen)
            inserted = cwa.audit_add_review_item(
                self.run_id, book_id, title, author_str, digest_prefix, fingerprint,
                summary, json.dumps(candidates_preview), overall, json.dumps(selection.get("reason") or ""),
            )
            if inserted:
                self.queued_review += 1
                review_queue_id = self._latest_review_item_id(book_id)

        applied = {}
        cover_outcome = "skipped"
        if decision.action == "applied":
            applied, success = self._apply(book_id, decision.fields_to_apply, library_root, cwa)
            if success and applied:
                self.auto_applied += 1
                if include_cover and not getattr(book, "has_cover", 0):
                    cover_outcome = self._apply_cover(book_id, book, chosen, library_root)
                if verify_applied and excerpt is not None and ai_available:
                    try:
                        proposed = dict(projection)
                        for field, value in applied.items():
                            proposed[field] = value
                        check = run_verify_applied(excerpt, proposed, book_id, cache, ai_timeout)
                        self._ai_calls += 1
                        if not bool(check.get("consistent")):
                            inserted = cwa.audit_add_review_item(
                                self.run_id, book_id, title, author_str, digest_prefix, fingerprint,
                                "Post-apply verification found discrepancies: {}".format(
                                    json.dumps(check.get("discrepancies") or [], ensure_ascii=False)[:300]),
                                json.dumps(serialize_provider_records(records, max_records=3)),
                                overall, json.dumps(selection.get("reason") or ""),
                            )
                            if inserted:
                                self.queued_review += 1
                                review_queue_id = self._latest_review_item_id(book_id)
                    except Exception as exc:
                        self.log.warning("Post-apply verification failed for book %s: %s", book_id, exc)

        # Metadata-complete book missing only its cover: apply the cover when the
        # record is trusted (overall confidence at or above the apply threshold).
        if decision.action == "no_change" and include_cover and not getattr(book, "has_cover", 0) and overall >= apply_threshold:
            cover_outcome = self._apply_cover(book_id, book, chosen, library_root)

        before_after = {
            field: {"before": _json_value(projection.get(field)), "after": _json_value(value)}
            for field, value in applied.items()
        }
        outcome_action = decision.action
        if decision.action == "applied" and not applied:
            outcome_action = "error"  # decision said apply, calibredb failed
        self._record_outcome(
            cwa, book_id, title, author_str, digest_prefix, projection, fingerprint,
            issues, fetch_queries, records, overall, chosen.get("source", {}).get("id", "") if isinstance(chosen.get("source"), dict) else "",
            Decision(outcome_action, decision.fields_to_apply, decision.queue_reason or "apply failed"),
            before_after, review_queue_id,
            extra_verdict={"identification": identification, "cover": cover_outcome},
        )

    def _book_file_path(self, book, library_root):
        preferred = {"EPUB": 0, "KEPUB": 1, "PDF": 2}
        candidates = sorted(
            (data for data in getattr(book, "data", None) or []
             if str(getattr(data, "format", "") or "").upper() in preferred),
            key=lambda data: preferred[str(data.format).upper()],
        )
        if not candidates:
            return None
        data = candidates[0]
        candidate = (library_root / book.path / (data.name + "." + data.format.lower())).resolve(strict=False)
        try:
            candidate.relative_to(library_root)
        except ValueError:
            return None
        if not candidate.is_file():
            return None
        return candidate

    def _excerpt_for_book(self, book, library_root):
        candidate = self._book_file_path(book, library_root)
        if candidate is None:
            return None
        try:
            return extract_book_excerpt(candidate)
        except Exception:
            return None

    def _identify(self, excerpt, cover_bytes, projection, book_id, ai_timeout,
                  cache, include_cover):
        """Identify an orphan-sparse book: text pass + optional vision pass."""
        text_result = None
        try:
            text_result = run_identify_text(excerpt, projection, book_id, cache, ai_timeout)
            self._ai_calls += 1
            self._consecutive_ai_errors = 0
        except OpenRouterCallError as exc:
            self._ai_unavailable = True
            if exc.status_code is not None:
                self._consecutive_ai_errors += 1
            self.log.warning("AI identify unavailable for book %s: %s", book_id, exc)
            return None
        except MetadataAIUnavailable as exc:
            self._ai_unavailable = True
            self._consecutive_ai_errors += 1
            self.log.warning("AI identify unavailable for book %s: %s", book_id, exc)
            return None
        if not text_result.get("title") and not text_result.get("queries"):
            return {"title": None, "authors": [], "queries": [], "identifiers": {},
                    "confidence": 0.0, "vision_agrees": False, "vision_note": "text pass could not identify"}
        vision_result = None
        if include_cover and cover_bytes and os.getenv("CWA_METADATA_AUDIT_VISION_MODEL", "").strip():
            try:
                vision_result = run_identify_vision(cover_bytes, book_id, cache, ai_timeout)
                self._ai_calls += 1
                self._consecutive_ai_errors = 0
            except MetadataAIUnavailable as exc:
                # Optional pass: vision failures never abort the run.
                self._ai_unavailable = True
                self.log.warning("Vision identify unavailable for book %s: %s", book_id, exc)
        return merge_identifications(text_result, vision_result)

    def _apply_cover(self, book_id, book, chosen_record, library_root):
        """Download and apply the chosen record's cover (advocate-protected)."""
        cover_url = str(chosen_record.get("cover") or "")
        if not cover_url or cover_url == generic_cover() or "generic_cover" in cover_url:
            return "skipped_no_url"
        try:
            from cps import helper
            ok, message = helper.save_cover_from_url(cover_url, book.path)
            if ok:
                self._write_change_log(book_id, {"cover": "cover.jpg"})
                self._mark_has_cover(book_id)
                self.log.info("Cover applied to book %s", book_id)
                return "applied"
            self.log.warning("Cover download failed for book %s: %s", book_id, message)
            return "failed:{}".format(str(message)[:80])
        except Exception as exc:
            self.log.warning("Cover apply error for book %s: %s", book_id, exc)
            return "failed:{}".format(str(exc)[:80])

    def _mark_has_cover(self, book_id):
        """Set books.has_cover=1 so the UI serves the applied cover.

        The cover_enforcer cascade embeds the file but never touches the books
        table; only the web edit flow sets has_cover. Use a dedicated sqlite
        connection (precedent: _create_backup).
        """
        try:
            library_root = Path(config.get_book_path()).resolve(strict=True)
            connection = sqlite3.connect(str(library_root / "metadata.db"), timeout=30)
            try:
                connection.execute("UPDATE books SET has_cover=1 WHERE id=?", (int(book_id),))
                connection.commit()
            finally:
                connection.close()
        except Exception as exc:
            self.log.warning("Could not set has_cover for book %s: %s", book_id, exc)

    def _identification_matches(self, identification, chosen_record):
        """Guard against hallucinated identifications: the chosen provider
        record must match the identified identity (title or ISBN)."""
        import re as _re
        identified_title = str(identification.get("title") or "").strip()
        record_title = str(chosen_record.get("title") or "")
        norm = lambda value: _re.sub(r"\s+", " ", str(value or "")).strip().casefold()
        if identified_title:
            norm_id = norm(identified_title)
            norm_record = norm(record_title)
            if norm_id and norm_record and (norm_id == norm_record or norm_id in norm_record or norm_record in norm_id):
                return True
        identified_isbn = (identification.get("identifiers") or {}).get("isbn")
        if identified_isbn:
            clean = lambda value: _re.sub(r"[^0-9Xx]", "", str(value or "")).upper()
            target = clean(identified_isbn)
            for value in (chosen_record.get("identifiers") or {}).values():
                if target and target == clean(value):
                    return True
        return False

    def _verify(self, excerpt, projection, book_id, ai_available, verify_complete,
                missing_core, ai_timeout, cache):
        use_ai = ai_available and excerpt is not None and (verify_complete or bool(missing_core))
        if not use_ai:
            return rule_based_audit(projection), [], {"isbn": [], "asin": []}
        try:
            result = run_verify(excerpt, projection, book_id, cache, ai_timeout)
            self._ai_calls += 1
            self._consecutive_ai_errors = 0
            issues = [issue for issue in result.get("issues") or [] if isinstance(issue, dict)]
            queries = [str(q)[:300] for q in result.get("search_queries") or [] if str(q).strip()][:3]
            detected = result.get("detected_identifiers") or {}
            return issues, queries, detected
        except OpenRouterCallError as exc:
            self._ai_unavailable = True
            if exc.status_code is not None:
                self._consecutive_ai_errors += 1
            self.log.warning("AI verify unavailable for book %s: %s", book_id, exc)
            return rule_based_audit(projection), [], {"isbn": [], "asin": []}
        except MetadataAIUnavailable as exc:
            self._ai_unavailable = True
            self._consecutive_ai_errors += 1
            self.log.warning("AI verify unavailable for book %s: %s", book_id, exc)
            return rule_based_audit(projection), [], {"isbn": [], "asin": []}

    def _fetch(self, queries, issues, search_service, provider_calls, locale,
               static_cover, projection, book_id):
        if not queries:
            title = str(projection.get("title") or "").strip()
            authors = ", ".join(projection.get("authors") or [])[:200]
            queries = ["{} {}".format(title, authors).strip()] if title else []
        if not queries or not provider_calls:
            return []
        reference = {
            "title": projection.get("title"),
            "authors": projection.get("authors") or [],
            "identifiers": projection.get("identifiers") or {},
        }
        ranked, _telemetry = search_service.search(
            provider_calls=provider_calls,
            queries=queries,
            generic_cover=static_cover,
            locale=locale,
            reference=reference,
            deadline_seconds=float(os.getenv("CWA_METADATA_SEARCH_DEADLINE_SECONDS", "6")),
            max_results=30,
        )
        return ranked

    def _select(self, excerpt, projection, records, book_id, ai_available, ai_timeout, cache,
                identification=None):
        if not ai_available:
            return self._deterministic_selection(records)
        try:
            result = run_select(excerpt, projection, records, book_id, cache, ai_timeout,
                                identification=identification)
            self._ai_calls += 1
            self._consecutive_ai_errors = 0
            return result
        except OpenRouterCallError as exc:
            self._ai_unavailable = True
            if exc.status_code is not None:
                self._consecutive_ai_errors += 1
            self.log.warning("AI select unavailable for book %s: %s", book_id, exc)
            return self._deterministic_selection(records)
        except MetadataAIUnavailable as exc:
            self._ai_unavailable = True
            self._consecutive_ai_errors += 1
            self.log.warning("AI select unavailable for book %s: %s", book_id, exc)
            return self._deterministic_selection(records)

    def _deterministic_selection(self, records):
        scored = sorted(
            enumerate(records),
            key=lambda item: float(item[1].get("confidence_score") or 0.0),
            reverse=True,
        )
        best_index, best = scored[0] if scored else (0, records[0] if records else {})
        return {
            "best_index": best_index,
            "overall_confidence": float(best.get("confidence_score") or 0.0),
            "field_updates": [],
            "apply": False,
            "reason": "deterministic fallback (AI unavailable)",
        }

    def _apply(self, book_id, fields, library_root, cwa):
        """Apply via calibredb set_metadata; retry transient DB locks."""
        applied = {}
        binary = self._calibredb_path()
        args = apply_args(book_id, fields, str(library_root))
        for attempt in range(1, APPLY_LOCKED_RETRIES + 1):
            try:
                result = subprocess.run(
                    [binary] + args,
                    capture_output=True, text=True, timeout=60, check=False,
                )
            except subprocess.TimeoutExpired:
                self.log.error("calibredb set_metadata timed out for book %s", book_id)
                self.errors += 1
                return {}, False
            if result.returncode == 0:
                applied = dict(fields)
                self._consecutive_apply_errors = 0
                self._write_change_log(book_id, applied)
                self.log.info("Applied metadata to book %s: %s", book_id, ", ".join(applied.keys()))
                return applied, True
            stderr = (result.stderr or "").lower()
            is_locked = "database is locked" in stderr or ("locked" in stderr and "database" in stderr)
            if is_locked:
                self.log.warning("calibredb locked for book %s (attempt %s), retrying", book_id, attempt)
                time.sleep(attempt)
                continue
            self.log.error(
                "calibredb set_metadata failed for book %s (rc=%s): %s | args=%s",
                book_id, result.returncode, (result.stderr or "")[-4000:], args,
            )
            self.errors += 1
            self._consecutive_apply_errors += 1
            if self._consecutive_apply_errors >= MAX_CONSECUTIVE_APPLY_ERRORS:
                raise RuntimeError("Exceeded maximum consecutive apply errors ({})".format(MAX_CONSECUTIVE_APPLY_ERRORS))
            return {}, False
        self.log.error("calibredb set_metadata stayed locked for book %s", book_id)
        self.errors += 1
        return {}, False

    def _calibredb_path(self):
        binary = constants.SUPPORTED_CALIBRE_BINARIES.get("calibredb", "calibredb")
        binaries_dir = getattr(config, "config_binariesdir", None)
        if binaries_dir:
            candidate = os.path.join(binaries_dir, binary)
            if os.path.isfile(candidate):
                return candidate
        return shutil.which("calibredb") or binary

    def _write_change_log(self, book_id, applied_fields):
        """Write a metadata_change_logs entry so cover_enforcer runs for the book."""
        try:
            os.makedirs(CHANGE_LOG_DIR, exist_ok=True)
            now = datetime.now()
            log_path = os.path.join(
                CHANGE_LOG_DIR,
                '{}-{}.json'.format(now.strftime("%Y%m%d%H%M%S"), book_id),
            )
            with open(log_path, "w", encoding="utf-8") as handle:
                json.dump(applied_fields, handle, indent=4, ensure_ascii=False)
        except Exception as exc:
            self.log.warning("Could not write metadata change log for book %s: %s", book_id, exc)

    def _has_pending_review(self, book_id):
        try:
            row = CWA_DB().cur.execute(
                "SELECT COUNT(*) FROM cwa_ai_metadata_review_queue WHERE book_id=? AND status='pending'",
                (int(book_id),),
            ).fetchone()
            return bool(row and row[0])
        except Exception:
            return False

    def _latest_review_item_id(self, book_id):
        try:
            row = CWA_DB().cur.execute(
                "SELECT id FROM cwa_ai_metadata_review_queue WHERE book_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
                (int(book_id),),
            ).fetchone()
            return row[0] if row else None
        except Exception:
            return None

    def _summary_for_review(self, selection, chosen):
        reason = str(selection.get("reason") or "")[:200]
        title = str(chosen.get("title") or "")
        author = ", ".join(str(a) for a in (chosen.get("authors") or [])[:2])
        return "Candidate '{}' by '{}'; AI overall confidence {:.0%}. {}".format(
            title[:80], author[:60], float(selection.get("overall_confidence") or 0.0), reason,
        )[:500]

    def _record_outcome(self, cwa, book_id, title, author_str, digest_prefix, projection,
                        fingerprint, issues, queries, records, overall, provider_id,
                        decision, before_after, review_queue_id, extra_verdict=None):
        action = decision.action
        if not before_after:
            before_after = {}
        severity = "info"
        if issues:
            severities = [str(issue.get("severity") or "low") for issue in issues]
            severity = "high" if "high" in severities else ("medium" if "medium" in severities else "low")
        elif action in ("queued", "applied"):
            severity = "low"
        verdict = {
            "issues": issues[:20],
            "queries": queries,
            "reason": decision.queue_reason[:300],
        }
        if extra_verdict:
            for key, value in extra_verdict.items():
                if value is not None:
                    verdict[key] = value
        cwa.audit_add_finding(
            self.run_id, book_id, title, author_str, severity, digest_prefix,
            json.dumps(verdict, ensure_ascii=False), len(records), provider_id,
            overall, action, json.dumps(before_after, ensure_ascii=False), review_queue_id,
        )

    # -- Finalize -------------------------------------------------------------

    def _finish_run(self, status, error_message=None):
        try:
            cwa = CWA_DB()
            duration = None
            if self.start_time is not None:
                duration = (datetime.now() - self.start_time).total_seconds()
            status_name = {
                STAT_FINISH_SUCCESS: "success",
                STAT_FAIL: "failed",
                STAT_CANCELLED: "cancelled",
            }.get(status, "failed")
            cwa.audit_finish_run(self.run_id, status_name, error_message, duration)
            if status_name == "cancelled" and self.auto_applied == 0 and self._backup_path and os.path.isfile(self._backup_path):
                try:
                    os.remove(self._backup_path)
                    self.log.info("Removed unused backup %s", self._backup_path)
                except OSError:
                    pass
            self._prune_backups()
        except Exception as exc:
            self.log.error("Could not finalize run: %s", exc)

        if status == STAT_FINISH_SUCCESS:
            self._handleSuccess()
        elif status == STAT_CANCELLED:
            self.stat = STAT_CANCELLED
            self.progress = 1.0
        else:
            self._handleError(error_message or "AI Metadata Audit failed")


def _json_value(value):
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)
