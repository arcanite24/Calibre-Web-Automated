"""Authenticated external catalog search UI and JSON API."""

from __future__ import annotations

import os
import threading

from flask import Blueprint, abort, jsonify, request
from flask_babel import gettext as _

from .. import limiter, logger
from ..cw_login import current_user, login_required
from ..render_template import render_title_template
from .epublibre import EpublibreAdapter
from .exceptions import ExternalSourceError
from .models import SearchRequest
from .registry import source_registry
from .service import search_sources
from .jobs import AcquisitionJobService


external_sources = Blueprint("external_sources", __name__, url_prefix="/external-sources")
log = logger.create()
_registry_lock = threading.Lock()
_registry_initialized = False


def _configured_source_ids() -> set[str]:
    raw_value = os.getenv("CWA_EXTERNAL_SOURCE_IDS", "")
    return {item.strip().casefold() for item in raw_value.split(",") if item.strip()}


def initialize_source_registry() -> None:
    global _registry_initialized
    if _registry_initialized:
        return
    with _registry_lock:
        if _registry_initialized:
            return
        enabled = _configured_source_ids()
        source_registry.register(EpublibreAdapter(), enabled="epublibre" in enabled)
        _registry_initialized = True


def _source_descriptors() -> list[dict]:
    initialize_source_registry()
    return [adapter.descriptor.to_dict() for adapter in source_registry.list()]


def _require_external_search() -> None:
    if not current_user.role_external_search():
        abort(403)


def _require_external_acquire() -> None:
    if not current_user.role_external_acquire():
        abort(403)


@external_sources.route("", methods=["GET"])
@external_sources.route("/", methods=["GET"])
@login_required
def index():
    _require_external_search()
    sources = _source_descriptors()
    return render_title_template(
        "external_sources.html",
        title=_("External Sources"),
        page="external-sources",
        sources=sources,
        acquisition_enabled=current_user.role_external_acquire(),
    )


@external_sources.route("/api/sources", methods=["GET"])
@login_required
def list_sources():
    _require_external_search()
    return jsonify({"sources": _source_descriptors()})


@external_sources.route("/api/search", methods=["POST"])
@login_required
@limiter.limit("10/minute")
def api_search():
    _require_external_search()
    initialize_source_registry()
    payload = request.get_json(silent=True) or {}
    try:
        source_ids = payload.get("sources") or []
        if not isinstance(source_ids, list) or not all(isinstance(item, str) for item in source_ids):
            raise ValueError("Sources must be a list of source IDs")
        formats = payload.get("formats") or []
        if not isinstance(formats, list) or not all(isinstance(item, str) for item in formats):
            raise ValueError("Formats must be a list")
        search_request = SearchRequest(
            query=str(payload.get("query") or ""),
            page=int(payload.get("page") or 1),
            page_size=int(payload.get("page_size") or 20),
            language=(str(payload["language"]) if payload.get("language") else None),
            formats=tuple(formats),
        )
        result = search_sources(source_registry, source_ids, search_request)
        log.info(
            "External source search user=%s sources=%s result_sources=%s failures=%s",
            current_user.name,
            source_ids,
            len(result["sources"]),
            len(result["failures"]),
        )
        return jsonify(result)
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc), "code": "invalid_request"}), 400


@external_sources.route("/api/items/<source_id>/<source_item_id>", methods=["GET"])
@login_required
@limiter.limit("20/minute")
def api_item(source_id: str, source_item_id: str):
    _require_external_search()
    initialize_source_registry()
    try:
        adapter = source_registry.get(source_id)
    except KeyError:
        abort(404)
    try:
        return jsonify({"item": adapter.get_item(source_item_id).to_dict()})
    except ExternalSourceError as exc:
        status = 404 if exc.code == "source_item_not_found" else 502
        return jsonify({"error": str(exc), "code": exc.code}), status
    except Exception:
        log.exception("Unexpected external item failure source=%s item=%s", source_id, source_item_id)
        return jsonify({"error": "Source item lookup failed", "code": "source_error"}), 502


def _job_service() -> AcquisitionJobService:
    initialize_source_registry()
    return AcquisitionJobService(source_registry)


def _visible_job_or_404(job_id: str) -> dict:
    job = _job_service().get(job_id)
    if job is None:
        abort(404)
    if not current_user.role_admin() and int(job["created_by_user_id"]) != int(current_user.id):
        abort(404)
    return job


@external_sources.route("/api/acquisitions", methods=["POST"])
@login_required
@limiter.limit("10/minute")
def create_acquisition():
    _require_external_acquire()
    payload = request.get_json(silent=True) or {}
    source_id = str(payload.get("source_id") or "").strip()
    source_item_id = str(payload.get("source_item_id") or "").strip()
    if not source_id or not source_item_id:
        return jsonify({"error": "source_id and source_item_id are required", "code": "invalid_request"}), 400
    try:
        job, created = _job_service().create(
            source_id=source_id,
            source_item_id=source_item_id,
            user_id=int(current_user.id),
            user_name=current_user.name,
        )
        return jsonify({"job": job, "created": created}), 201 if created else 200
    except KeyError:
        return jsonify({"error": "Source is disabled or unavailable", "code": "source_disabled"}), 404
    except ExternalSourceError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), 502
    except Exception:
        log.exception("Failed to create acquisition source=%s item=%s", source_id, source_item_id)
        return jsonify({"error": "Could not create acquisition job", "code": "job_create_failed"}), 500


@external_sources.route("/api/acquisitions", methods=["GET"])
@login_required
def list_acquisitions():
    _require_external_acquire()
    user_id = None if current_user.role_admin() else int(current_user.id)
    return jsonify({"jobs": _job_service().list(user_id=user_id, limit=request.args.get("limit", 100))})


@external_sources.route("/api/acquisitions/<job_id>", methods=["GET"])
@login_required
def get_acquisition(job_id: str):
    _require_external_acquire()
    return jsonify({"job": _visible_job_or_404(job_id)})


@external_sources.route("/api/acquisitions/<job_id>/cancel", methods=["POST"])
@login_required
def cancel_acquisition(job_id: str):
    _require_external_acquire()
    _visible_job_or_404(job_id)
    try:
        return jsonify(
            {
                "job": _job_service().cancel(
                    job_id, actor_user_id=int(current_user.id), actor_user_name=current_user.name
                )
            }
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_job_state"}), 409


@external_sources.route("/api/acquisitions/<job_id>/retry", methods=["POST"])
@login_required
def retry_acquisition(job_id: str):
    _require_external_acquire()
    _visible_job_or_404(job_id)
    try:
        return jsonify(
            {
                "job": _job_service().retry(
                    job_id, actor_user_id=int(current_user.id), actor_user_name=current_user.name
                )
            }
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_job_state"}), 409
