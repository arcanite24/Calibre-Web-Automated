# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2025 Calibre-Web contributors
# Copyright (C) 2024-2025 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

import importlib
import inspect
import json
import os
import re
import sys
import threading
import time
import zipfile
from pathlib import Path

from flask import Blueprint, request, url_for, make_response, jsonify, copy_current_request_context
from .cw_login import current_user
from flask_babel import get_locale
from sqlalchemy.exc import InvalidRequestError, OperationalError
from sqlalchemy.orm.attributes import flag_modified

from cps.services.Metadata import Metadata
from cps.isoLanguages import get_lang3, get_language_name
from .metadata_ai import MetadataAIUnavailable, extract_book_excerpt, openrouter_metadata_client
from .metadata_search_service import metadata_search_service
from . import calibre_db, config, constants, limiter, logger, ub
from .usermanagement import user_login_required


meta = Blueprint("metadata", __name__)

log = logger.create()

new_list = list()
meta_dir = os.path.join(constants.BASE_DIR, "cps", "metadata_provider")
modules = os.listdir(os.path.join(constants.BASE_DIR, "cps", "metadata_provider"))
for f in modules:
    if os.path.isfile(os.path.join(meta_dir, f)) and not f.endswith("__init__.py"):
        a = os.path.basename(f)[:-3]
        try:
            importlib.import_module("cps.metadata_provider." + a)
            new_list.append(a)
        except (IndentationError, SyntaxError) as e:
            log.error("Syntax error for metadata source: {} - {}".format(a, e))
        except ImportError as e:
            log.debug("Import error for metadata source: {} - {}".format(a, e))


def list_classes(provider_list):
    classes = list()
    for element in provider_list:
        for name, obj in inspect.getmembers(
            sys.modules["cps.metadata_provider." + element]
        ):
            if (
                inspect.isclass(obj)
                and name != "Metadata"
                and issubclass(obj, Metadata)
            ):
                classes.append(obj())
    return classes


cl = list_classes(new_list)
# Alphabetises the list of Metadata providers
cl.sort(key=lambda x: x.__class__.__name__)


DEFAULT_PROVIDER_HIERARCHY = ["hardcover", "openlibrary", "google"]
_settings_cache = {"expires_at": 0.0, "hierarchy": DEFAULT_PROVIDER_HIERARCHY, "enabled": {}}
_settings_cache_lock = threading.Lock()


def _get_metadata_runtime_settings() -> dict:
    """Load CWA provider settings at most once per short cache window."""
    now = time.monotonic()
    with _settings_cache_lock:
        if _settings_cache["expires_at"] > now:
            return {
                "hierarchy": list(_settings_cache["hierarchy"]),
                "enabled": dict(_settings_cache["enabled"]),
            }
    try:
        scripts_path = os.path.join(constants.BASE_DIR, "scripts")
        if scripts_path not in sys.path:
            sys.path.insert(1, scripts_path)
        from cwa_db import CWA_DB  # type: ignore
        cwa_db = CWA_DB()
        settings = cwa_db.get_cwa_settings()
        from cps.cwa_functions import parse_metadata_providers_enabled

        hierarchy_raw = (settings or {}).get("metadata_provider_hierarchy", DEFAULT_PROVIDER_HIERARCHY)
        hierarchy = json.loads(hierarchy_raw) if isinstance(hierarchy_raw, str) else hierarchy_raw
        if not isinstance(hierarchy, list):
            hierarchy = DEFAULT_PROVIDER_HIERARCHY
        hierarchy = [str(provider_id) for provider_id in hierarchy if isinstance(provider_id, str)]
        enabled = parse_metadata_providers_enabled((settings or {}).get("metadata_providers_enabled", "{}"))
    except Exception as exc:
        log.warning("Error loading metadata provider settings: %s", type(exc).__name__)
        hierarchy = list(_settings_cache["hierarchy"] or DEFAULT_PROVIDER_HIERARCHY)
        enabled = dict(_settings_cache["enabled"])
    with _settings_cache_lock:
        _settings_cache.update(
            expires_at=now + float(os.getenv("CWA_METADATA_SETTINGS_CACHE_SECONDS", "30")),
            hierarchy=hierarchy or DEFAULT_PROVIDER_HIERARCHY,
            enabled=enabled,
        )
    return {"hierarchy": list(hierarchy), "enabled": dict(enabled)}


def _get_global_provider_enabled_map() -> dict:
    return _get_metadata_runtime_settings()["enabled"]


def _active_providers(active: dict, runtime: dict):
    hierarchy = runtime["hierarchy"]
    order = {provider_id: index for index, provider_id in enumerate(hierarchy)}
    selected = [
        provider for provider in cl
        if active.get(provider.__id__, provider.__id__ in hierarchy)
        and bool(runtime["enabled"].get(provider.__id__, True))
    ]
    selected.sort(key=lambda provider: (order.get(provider.__id__, len(order)), provider.__name__.casefold()))
    maximum = max(1, int(os.getenv("CWA_METADATA_SEARCH_MAX_PROVIDERS", "4")))
    return selected[:maximum]


def _split_authors(raw: str):
    return [author.strip() for author in re.split(r"\s+&\s+", raw or "") if author.strip()]


def _safe_book_path(book_id: int) -> Path:
    book = calibre_db.get_book(book_id)
    if not book:
        raise ValueError("Book not found")
    preferred = {"EPUB": 0, "KEPUB": 1, "PDF": 2}
    candidates = sorted(
        (data for data in book.data if str(data.format or "").upper() in preferred),
        key=lambda data: preferred[str(data.format).upper()],
    )
    if not candidates:
        raise ValueError("No supported book format")
    data = candidates[0]
    library_root = Path(config.get_book_path()).resolve(strict=True)
    candidate = (library_root / book.path / (data.name + "." + data.format.lower())).resolve(strict=True)
    try:
        candidate.relative_to(library_root)
    except ValueError as exc:
        raise ValueError("Book path leaves the configured library") from exc
    if not candidate.is_file():
        raise ValueError("Book file not found")
    return candidate


def _ai_record(inference: dict, excerpt_digest: str, generic_cover: str, locale) -> dict:
    identifiers = {}
    if inference.get("isbn_13"):
        identifiers["isbn"] = inference["isbn_13"]
    elif inference.get("isbn_10"):
        identifiers["isbn"] = inference["isbn_10"]
    language = inference.get("language")
    if language:
        try:
            language = get_language_name(locale, get_lang3(language))
        except Exception:
            language = str(language)
    return {
        "id": "ai-" + excerpt_digest[:12],
        "title": inference.get("title") or "",
        "authors": inference.get("authors") or [],
        "url": "https://openrouter.ai/",
        "source": {
            "id": "ai-inference",
            "description": "AI inference — review before applying",
            "link": "https://openrouter.ai/",
        },
        "cover": generic_cover,
        "description": "",
        "series": inference.get("series"),
        "series_index": inference.get("series_index") or 0,
        "identifiers": identifiers,
        "publisher": inference.get("publisher"),
        "publishedDate": str(inference.get("published_year") or ""),
        "rating": 0,
        "languages": [language] if language else [],
        "tags": [],
        "format": "AI-assisted",
        "confidence_score": inference.get("confidence"),
        "match_reason": inference.get("evidence") or "Inferred from the first and last pages",
    }


@meta.route("/metadata/provider")
@user_login_required
def metadata_provider():
    active = current_user.view_settings.get("metadata", {})
    runtime = _get_metadata_runtime_settings()
    global_enabled = runtime["enabled"]
    provider = list()
    for c in cl:
        ac = active.get(c.__id__, c.__id__ in runtime["hierarchy"])
        provider.append(
            {
                "name": c.__name__,
                "active": ac,
                "initial": ac,
                "id": c.__id__,
                "globally_enabled": bool(global_enabled.get(c.__id__, True)),
            }
        )
    return make_response(jsonify(provider))


@meta.route("/metadata/provider", methods=["POST"])
@meta.route("/metadata/provider/<prov_name>", methods=["POST"])
@user_login_required
def metadata_change_active_provider(prov_name):
    new_state = request.get_json()
    active = current_user.view_settings.get("metadata", {})
    active[new_state["id"]] = new_state["value"]
    current_user.view_settings["metadata"] = active
    try:
        try:
            flag_modified(current_user, "view_settings")
        except AttributeError:
            pass
        ub.session.commit()
    except (InvalidRequestError, OperationalError):
        log.error("Invalid request received: {}".format(request))
        return "Invalid request", 400
    if "initial" in new_state and prov_name:
        data = []
        provider = next((c for c in cl if c.__id__ == prov_name), None)
        # Respect global disablement for preview search as well
        global_enabled = _get_global_provider_enabled_map()
        if provider is not None:
            if bool(global_enabled.get(provider.__id__, True)):
                try:
                    preview_query = " ".join(str(new_state.get("query", "")).split())[:300]
                    data, _ = metadata_search_service.search(
                        provider_calls=[(provider.__id__, copy_current_request_context(provider.search))],
                        queries=[preview_query],
                        generic_cover=url_for("static", filename="generic_cover.svg"),
                        locale=str(get_locale()),
                        reference={"title": preview_query, "authors": [], "identifiers": {}},
                        deadline_seconds=float(os.getenv("CWA_METADATA_SEARCH_DEADLINE_SECONDS", "6")),
                    )
                except Exception as exc:
                    log.warning("Metadata provider %s failed (%s)", provider.__class__.__name__, type(exc).__name__)
                    data = []
            else:
                data = []
        if not data:
            return make_response(jsonify([]))
        return make_response(jsonify(data))
    return ""


@meta.route("/metadata/search", methods=["POST"])
@user_login_required
@limiter.limit("20/minute")
def metadata_search():
    form = request.form.to_dict()
    query = " ".join((form.get("query") or "").split())[:300]
    active = current_user.view_settings.get("metadata", {})
    locale = get_locale()
    if not query:
        return make_response(jsonify([]))

    static_cover = url_for("static", filename="generic_cover.svg")
    authors = _split_authors(form.get("authors", ""))
    try:
        identifiers = json.loads(form.get("identifiers", "{}"))
        if not isinstance(identifiers, dict):
            identifiers = {}
    except (TypeError, ValueError):
        identifiers = {}
    current = {
        "title": form.get("title") or query,
        "authors": authors,
        "identifiers": identifiers,
        "publisher": form.get("publisher") or None,
        "series": form.get("series") or None,
    }

    ai_status = "disabled"
    ai_record = None
    queries = [query]
    reference = dict(current)
    ai_requested = form.get("ai_assist", "false").lower() in ("1", "true", "yes")
    ai_enabled = os.getenv("CWA_METADATA_AI_ENABLED", "false").lower() in ("1", "true", "yes")
    if ai_requested and ai_enabled and form.get("book_id"):
        try:
            excerpt = extract_book_excerpt(_safe_book_path(int(form["book_id"])))
            inference = openrouter_metadata_client.infer(excerpt, current)
            ai_record = _ai_record(inference, excerpt.digest, static_cover, locale)
            inferred_title = inference.get("title") or current["title"]
            inferred_authors = inference.get("authors") or current["authors"]
            reference = {
                **current,
                "title": inferred_title,
                "authors": inferred_authors,
                "identifiers": {
                    **identifiers,
                    **({"isbn": inference["isbn_13"]} if inference.get("isbn_13") else {}),
                    **({"isbn": inference["isbn_10"]} if not inference.get("isbn_13") and inference.get("isbn_10") else {}),
                },
            }
            queries = list(inference.get("queries") or []) + [query]
            ai_status = "used"
        except (MetadataAIUnavailable, ValueError, OSError, zipfile.BadZipFile) as exc:
            ai_status = "unavailable"
            log.info("AI metadata assistance unavailable (%s)", type(exc).__name__)
        except Exception as exc:
            ai_status = "failed"
            log.warning("AI metadata assistance failed (%s)", type(exc).__name__)
    elif ai_requested:
        ai_status = "unavailable"

    runtime = _get_metadata_runtime_settings()
    selected = _active_providers(active, runtime)
    provider_calls = [
        (provider.__id__, copy_current_request_context(provider.search))
        for provider in selected
    ]
    data, telemetry = metadata_search_service.search(
        provider_calls=provider_calls,
        queries=queries,
        generic_cover=static_cover,
        locale=str(locale),
        reference=reference,
        deadline_seconds=float(os.getenv("CWA_METADATA_SEARCH_DEADLINE_SECONDS", "6")),
        max_results=int(os.getenv("CWA_METADATA_SEARCH_MAX_RESULTS", "30")),
    )
    if ai_record and ai_record.get("title"):
        data.insert(0, ai_record)
    if telemetry["timed_out"]:
        log.info("Metadata search deadline reached for providers: %s", ", ".join(telemetry["timed_out"]))
    if telemetry["failed"]:
        log.info("Metadata providers failed: %s", ", ".join(sorted(telemetry["failed"])))
    log.info(
        "Metadata search completed in %d ms (%d results, %d cache hits)",
        telemetry["elapsed_ms"], len(data), telemetry["cache_hits"],
    )
    response = make_response(jsonify(data))
    response.headers["X-CWA-Metadata-Elapsed-Ms"] = str(telemetry["elapsed_ms"])
    response.headers["X-CWA-Metadata-Cache-Hits"] = str(telemetry["cache_hits"])
    response.headers["X-CWA-Metadata-AI"] = ai_status
    return response
