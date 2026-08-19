# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""AI metadata audit blueprint: overview, start/cancel/status, findings,
review queue, scheduling. Admin-only for v1 (writes to the Calibre DB are
admin domain). Design contract: AI_METADATA_AUDIT_PLAN.md §10, §11.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from apscheduler.triggers.date import DateTrigger
from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from flask_babel import gettext as _

from cps import logger, config
from cps.ai_metadata_audit import (
    apply_args,
    audit_locale,
    current_metadata_projection,
    metadata_fingerprint,
)
from cps.render_template import render_title_template
from cps.services.background_scheduler import BackgroundScheduler
from cps.services.worker import WorkerThread
from cps.tasks.ai_metadata_audit import TaskAIMetadataAudit
from cps.usermanagement import user_login_required

if '/app/calibre-web-automated/scripts/' not in sys.path:
    sys.path.insert(1, '/app/calibre-web-automated/scripts/')
from cwa_db import CWA_DB  # noqa: E402

log = logger.create()

ai_metadata_audit = Blueprint("ai_metadata_audit", __name__)

MAX_SCOPE_IDS = 10000
MAX_SCOPE_IDS_STRING = 65536
REVIEW_PAGE_SIZE = 50


def _admin_required():
    from cps.cw_login import current_user
    if not current_user.role_admin():
        abort(403)


def _settings() -> dict:
    return CWA_DB().cwa_settings


def _validated_scope(raw_scope: str):
    """Validate and normalize the scope string; raise ValueError on invalid input."""
    scope = (raw_scope or "").strip()
    if not scope or scope == "all":
        return "all"
    if scope.startswith("ids:"):
        ids_part = scope[4:].strip()
        if len(ids_part) > MAX_SCOPE_IDS_STRING:
            raise ValueError("Too many book IDs")
        ids = []
        for raw in ids_part.split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                ids.append(int(raw))
            except ValueError:
                raise ValueError("Invalid book ID: {}".format(raw)) from None
            if len(ids) > MAX_SCOPE_IDS:
                raise ValueError("Too many book IDs (max {})".format(MAX_SCOPE_IDS))
        if not ids:
            raise ValueError("No book IDs provided")
        return "ids:" + ",".join(str(book_id) for book_id in ids[:MAX_SCOPE_IDS])
    if scope.startswith("shelf:"):
        try:
            shelf_id = int(scope.split(":", 1)[1])
        except (ValueError, IndexError):
            raise ValueError("Invalid shelf") from None
        return "shelf:{}".format(shelf_id)
    raise ValueError("Invalid scope")


def _validated_mode(raw_mode: str):
    mode = (raw_mode or "").strip() or "audit_only"
    if mode not in ("audit_only", "fill_missing", "full"):
        raise ValueError("Invalid mode")
    return mode


def _estimate(run_scope: str):
    """Candidate count + rough duration estimate at the current rate limit."""
    try:
        from cps import db as calibre_db_module
        from cps import calibre_db

        session = calibre_db.session
        if run_scope.startswith("ids:"):
            ids = [int(part) for part in run_scope[4:].split(",") if part.strip()]
            count = session.query(calibre_db_module.Books.id).filter(calibre_db_module.Books.id.in_(ids)).count()
        elif run_scope.startswith("shelf:"):
            from cps import ub
            try:
                shelf_id = int(run_scope.split(":", 1)[1])
                ids = [row[0] for row in ub.session.query(ub.BookShelf.book_id).filter(ub.BookShelf.shelf == shelf_id).all()]
                count = session.query(calibre_db_module.Books.id).filter(calibre_db_module.Books.id.in_(ids)).count() if ids else 0
            except Exception:
                count = 0
        else:
            count = session.query(calibre_db_module.Books.id).count()
        rate_limit = 2.0
        try:
            rate_limit = float(_settings().get("ai_metadata_audit_rate_limit_seconds", 2.0) or 2.0)
        except (TypeError, ValueError):
            pass
        estimate_seconds = count * (rate_limit + 12.0)  # ~12s AI+provider budget per book
        return count, estimate_seconds
    except Exception:
        return None, None


@ai_metadata_audit.route("/cwa-ai-metadata-audit", methods=["GET"])
@user_login_required
def overview():
    _admin_required()
    settings = _settings()
    cwa = CWA_DB()
    active_run = cwa.audit_get_active_run()
    runs = cwa.audit_list_runs(limit=50)
    pending_count = cwa.audit_review_count_pending()

    shelves = []
    try:
        from cps import ub
        shelves = ub.session.query(ub.Shelf).order_by(ub.Shelf.name.asc()).all()
    except Exception as exc:
        log.warning("Could not load shelves: %s", exc)

    scope = request.args.get("scope", "all")
    try:
        scope = _validated_scope(scope)
    except ValueError:
        scope = "all"
    estimate_count, estimate_seconds = _estimate(scope)

    return render_title_template(
        "cwa_ai_metadata_audit.html",
        title=_("Calibre-Web Automated - AI Metadata Audit"),
        page="cwa-ai-metadata-audit",
        settings=settings,
        active_run=active_run,
        runs=runs,
        pending_count=pending_count,
        shelves=shelves,
        scope=scope,
        estimate_count=estimate_count,
        estimate_seconds=estimate_seconds,
    )


@ai_metadata_audit.route("/cwa-ai-metadata-audit/start", methods=["POST"])
@user_login_required
def start_run():
    _admin_required()
    try:
        scope = _validated_scope(request.form.get("scope", "all"))
        mode = _validated_mode(request.form.get("mode", ""))
        batch_size_raw = request.form.get("batch_size", "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    batch_size = None
    if batch_size_raw is not None and str(batch_size_raw).strip() != "":
        try:
            batch_size = int(batch_size_raw)
        except ValueError:
            batch_size = None

    settings = _settings()
    if not bool(int(settings.get("ai_metadata_audit_enabled", 0) or 0)):
        return jsonify({"error": _("AI Metadata Audit is disabled in settings")}), 400

    from cps.cw_login import current_user
    task = TaskAIMetadataAudit(
        trigger_type="manual",
        requested_by=current_user.name or "System",
        scope=scope,
        mode=mode,
        batch_size=batch_size,
    )
    WorkerThread.add(current_user.name or "System", task, hidden=False)
    return jsonify({"status": "started", "task_id": str(task.id)}), 200


@ai_metadata_audit.route("/cwa-ai-metadata-audit/cancel", methods=["POST"])
@user_login_required
def cancel_run():
    _admin_required()
    cwa = CWA_DB()
    active_run = cwa.audit_get_active_run()
    if active_run is None:
        return jsonify({"error": _("No active run")}), 400
    task_id = active_run.get("task_id")
    if task_id:
        WorkerThread.end_task(str(task_id))
    try:
        cwa.audit_heartbeat(int(active_run["id"]), cancel_requested=1)
    except Exception:
        pass
    return jsonify({"status": "cancelling"}), 200


@ai_metadata_audit.route("/cwa-ai-metadata-audit/status", methods=["GET"])
@user_login_required
def status():
    _admin_required()
    cwa = CWA_DB()
    active_run = cwa.audit_get_active_run()
    data = {
        "active": active_run is not None,
        "run": active_run,
        "pending_review": cwa.audit_review_count_pending(),
    }
    return jsonify(data)


@ai_metadata_audit.route("/cwa-ai-metadata-audit/reset-stale", methods=["POST"])
@user_login_required
def reset_stale():
    _admin_required()
    stale_minutes = int(os.getenv("CWA_METADATA_AUDIT_STALE_RUN_MINUTES", "30") or 30)
    reconciled = CWA_DB().audit_reconcile_stale_runs(stale_minutes)
    return jsonify({"status": "ok", "reconciled": reconciled}), 200


@ai_metadata_audit.route("/cwa-ai-metadata-audit/retry/<int:run_id>", methods=["POST"])
@user_login_required
def retry_run(run_id):
    _admin_required()
    cwa = CWA_DB()
    previous = cwa.audit_get_run(run_id)
    if previous is None:
        return jsonify({"error": _("Run not found")}), 404
    if previous.get("status") == "running":
        return jsonify({"error": _("Run is still active")}), 400
    if cwa.audit_get_active_run() is not None:
        return jsonify({"error": _("Another run is active")}), 400

    settings = _settings()
    if not bool(int(settings.get("ai_metadata_audit_enabled", 0) or 0)):
        return jsonify({"error": _("AI Metadata Audit is disabled in settings")}), 400

    from cps.cw_login import current_user
    task = TaskAIMetadataAudit(
        trigger_type="manual",
        requested_by=current_user.name or "System",
        scope=str(previous.get("scope") or "all"),
        mode=str(previous.get("mode") or "audit_only"),
        batch_size=int(previous.get("batch_size") or 0),
        resume_from_run_id=run_id,
    )
    WorkerThread.add(current_user.name or "System", task, hidden=False)
    return jsonify({"status": "started", "task_id": str(task.id)}), 200


@ai_metadata_audit.route("/cwa-ai-metadata-audit/runs/<int:run_id>/findings", methods=["GET"])
@user_login_required
def findings(run_id):
    _admin_required()
    cwa = CWA_DB()
    run = cwa.audit_get_run(run_id)
    if run is None:
        abort(404)
    rows = cwa.audit_findings_for_run(run_id)
    findings_data = []
    for row in rows:
        row = dict(row)
        try:
            row["ai_verdict"] = json.loads(row.get("ai_verdict") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            row["ai_verdict"] = {}
        try:
            row["applied_fields"] = json.loads(row.get("applied_fields") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            row["applied_fields"] = {}
        findings_data.append(row)
    return render_title_template(
        "cwa_ai_metadata_audit_findings.html",
        title=_("Calibre-Web Automated - AI Metadata Audit Findings"),
        page="cwa-ai-metadata-audit-findings",
        run=run,
        findings=findings_data,
    )


def _parse_review_items(items):
    """Decode JSON columns of review rows into Python values.

    Returns a NEW list; mutating the loop variable in place would leave the
    caller's rows untouched (string JSON columns would reach the template).
    """
    parsed = []
    for item in items:
        row = dict(item)
        try:
            row["candidates_json"] = json.loads(row.get("candidates_json") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            row["candidates_json"] = []
        try:
            row["reasons"] = json.loads(row.get("reasons") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            row["reasons"] = []
        parsed.append(row)
    return parsed


@ai_metadata_audit.route("/cwa-ai-metadata-audit/review", methods=["GET"])
@user_login_required
def review_queue():
    _admin_required()
    cwa = CWA_DB()
    page = max(0, int(request.args.get("page", 0) or 0))
    items = _parse_review_items(
        cwa.audit_review_pending_list(limit=REVIEW_PAGE_SIZE, offset=page * REVIEW_PAGE_SIZE)
    )
    total = cwa.audit_review_count_pending()
    return render_title_template(
        "cwa_ai_metadata_review.html",
        title=_("Calibre-Web Automated - AI Metadata Review Queue"),
        page="cwa-ai-metadata-review",
        items=items,
        current_page=page,
        total=total,
        page_size=REVIEW_PAGE_SIZE,
    )


@ai_metadata_audit.route("/cwa-ai-metadata-audit/review/<int:queue_id>/<action>", methods=["POST"])
@user_login_required
def review_action(queue_id, action):
    _admin_required()
    if action not in ("accept", "reject", "skip"):
        return jsonify({"error": _("Invalid action")}), 400

    from cps.cw_login import current_user
    cwa = CWA_DB()
    item = cwa.audit_review_item(queue_id)
    if item is None:
        return jsonify({"error": _("Review item not found")}), 404
    if item.get("status") != "pending":
        return jsonify({"error": _("Item already reviewed")}), 400

    if action == "accept":
        # Staleness guard: the book's metadata must be unchanged since queuing.
        try:
            from cps import calibre_db
            book = calibre_db.get_book(int(item["book_id"]))
            if book is not None:
                current_fingerprint = metadata_fingerprint(current_metadata_projection(book))
                if current_fingerprint != item.get("current_metadata_fingerprint"):
                    return jsonify({
                        "error": _("Book metadata changed since it was queued; re-run the audit instead of accepting.")
                    }), 409
        except Exception as exc:
            log.warning("Fingerprint check failed for review item %s: %s", queue_id, exc)

        applied = _apply_review_item(item)
        if applied is None:
            return jsonify({"error": _("Apply failed; see server log")}), 500
        if not cwa.audit_review_transition(queue_id, "accepted", current_user.name or "System"):
            return jsonify({"error": _("Item was already reviewed by someone else")}), 409
        return jsonify({"status": "accepted", "applied_fields": list(applied.keys())}), 200

    if not cwa.audit_review_transition(queue_id, action, current_user.name or "System"):
        return jsonify({"error": _("Item was already reviewed by someone else")}), 409
    return jsonify({"status": action}), 200


def _apply_review_item(item):
    """Apply the stored candidates via calibredb, with a backup when needed."""
    try:
        candidates = json.loads(item.get("candidates_json") or "[]")
        if not candidates:
            return {}
        chosen = candidates[0]
        fields = {}
        for field in ("title", "authors", "description", "publisher", "tags",
                      "series", "rating", "published_date", "identifiers"):
            value = chosen.get(field)
            if value not in (None, "", 0, [], {}):
                fields[field] = value
        if not fields:
            return {}

        from cps.tasks.ai_metadata_audit import BACKUP_DIR
        from cps import db as calibre_db_module
        library_root = Path(config.get_book_path()).resolve(strict=True)
        backup_path = None
        try:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            import sqlite3 as _sqlite3
            source = _sqlite3.connect(str(library_root / "metadata.db"))
            try:
                backup_path = os.path.join(BACKUP_DIR, "review-accept-{}.db".format(int(item["id"])))
                destination = _sqlite3.connect(backup_path)
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            finally:
                source.close()
        except Exception as exc:
            log.warning("Review-accept backup failed: %s", exc)
            backup_path = None

        binary = os.path.join(getattr(config, "config_binariesdir", "") or "", "calibredb") if getattr(config, "config_binariesdir", None) else "calibredb"
        import shutil as _shutil
        binary = _shutil.which("calibredb") or binary
        args = apply_args(int(item["book_id"]), fields, str(library_root))
        result = _run_calibredb(binary, args)
        if result is None:
            return None
        # Enforcement cascade: write the change log so cover_enforcer runs.
        from cps.tasks.ai_metadata_audit import CHANGE_LOG_DIR
        os.makedirs(CHANGE_LOG_DIR, exist_ok=True)
        log_path = os.path.join(CHANGE_LOG_DIR, "{}-{}.json".format(datetime.now().strftime("%Y%m%d%H%M%S"), int(item["book_id"])))
        with open(log_path, "w", encoding="utf-8") as handle:
            json.dump(fields, handle, indent=4, ensure_ascii=False)
        return fields
    except Exception as exc:
        log.error("Review accept apply failed: %s", exc)
        return None


def _run_calibredb(binary, args):
    import subprocess
    for attempt in range(1, 4):
        try:
            result = subprocess.run([binary] + args, capture_output=True, text=True, timeout=60, check=False)
        except subprocess.TimeoutExpired:
            return None
        if result.returncode == 0:
            return result
        stderr = (result.stderr or "").lower()
        if "database is locked" in stderr or ("locked" in stderr and "database" in stderr):
            import time
            time.sleep(attempt)
            continue
        log.error("calibredb failed: %s", (result.stderr or "")[:300])
        return None
    return None


@ai_metadata_audit.route("/cwa-ai-metadata-audit/schedule/<int:delay>", methods=["GET"])
@user_login_required
def schedule_run(delay):
    """Schedule a one-off audit run (5 or 15 minutes), persist intent, and
    register an immediate in-process DateTrigger (dual-path, R2-10)."""
    _admin_required()
    delay = max(1, min(60, delay))
    settings = _settings()
    if not bool(int(settings.get("ai_metadata_audit_enabled", 0) or 0)):
        return jsonify({"error": _("AI Metadata Audit is disabled in settings")}), 400

    from cps.cw_login import current_user
    username = current_user.name or "System"
    scheduler = BackgroundScheduler()
    if not scheduler:
        return jsonify({"error": _("Scheduler unavailable")}), 503

    run_at_local = datetime.now() + timedelta(minutes=delay)
    run_at_utc_iso = run_at_local.astimezone(timezone.utc).replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")

    row_id = None
    try:
        row_id = CWA_DB().scheduled_add_job("ai_metadata_audit", run_at_utc_iso, username=username, title="AI Metadata Audit")
    except Exception as exc:
        log.error("Failed to record scheduled audit: %s", exc)

    def _trigger_audit(sid=row_id, u=username):
        try:
            if sid is not None:
                if not CWA_DB().scheduled_mark_dispatched(int(sid)):
                    return
            task = TaskAIMetadataAudit(trigger_type="scheduled", requested_by=u)
            WorkerThread.add(u, task, hidden=False)
        except Exception as exc:
            log.error("Scheduled audit trigger failed: %s", exc)

    job = scheduler.schedule(
        func=_trigger_audit,
        trigger=DateTrigger(run_date=run_at_local),
        name="AI Metadata Audit (scheduled)",
    )
    try:
        if row_id is not None and job is not None:
            CWA_DB().scheduled_update_job_id(int(row_id), str(job.id))
    except Exception:
        pass
    return jsonify({"status": "scheduled", "run_at": run_at_local.isoformat(), "schedule_id": row_id}), 200
