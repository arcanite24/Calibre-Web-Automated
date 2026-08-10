# -*- coding: utf-8 -*-
"""Bounded, cached and relevance-ranked interactive metadata search."""

from __future__ import annotations

import concurrent.futures
import copy
import os
import re
import threading
import time
from dataclasses import asdict, is_dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from cps.utils.text_similarity import author_list_similarity, normalize_string, normalized_levenshtein_similarity


ProviderCall = Tuple[str, Callable[[str, str, str], Optional[Iterable[Any]]]]


class _TTLCache:
    def __init__(self, max_entries: int = 256):
        self._max_entries = max_entries
        self._values: Dict[Tuple[str, str, str], Tuple[float, List[Dict[str, Any]]]] = {}
        self._lock = threading.Lock()

    def get(self, key: Tuple[str, str, str]) -> Optional[List[Dict[str, Any]]]:
        now = time.monotonic()
        with self._lock:
            cached = self._values.get(key)
            if not cached:
                return None
            expires_at, value = cached
            if expires_at <= now:
                self._values.pop(key, None)
                return None
            return copy.deepcopy(value)

    def put(self, key: Tuple[str, str, str], value: List[Dict[str, Any]], ttl_seconds: float) -> None:
        with self._lock:
            if len(self._values) >= self._max_entries:
                oldest_key = min(self._values, key=lambda item: self._values[item][0])
                self._values.pop(oldest_key, None)
            self._values[key] = (time.monotonic() + ttl_seconds, copy.deepcopy(value))


_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=max(4, min(12, int(os.getenv("CWA_METADATA_SEARCH_WORKERS", "8")))),
    thread_name_prefix="metadata-search",
)


def _record_to_dict(record: Any) -> Dict[str, Any]:
    if is_dataclass(record):
        return asdict(record)
    if isinstance(record, Mapping):
        return dict(record)
    raise TypeError("Metadata providers must return dataclasses or mappings")


def _clean_isbn(value: Any) -> str:
    return re.sub(r"[^0-9Xx]", "", str(value or "")).upper()


def _identifier_values(record: Mapping[str, Any]) -> set[str]:
    values = set()
    for key, value in (record.get("identifiers") or {}).items():
        if "isbn" in str(key).lower():
            cleaned = _clean_isbn(value)
            if cleaned:
                values.add(cleaned)
    return values


def _rank_record(record: Dict[str, Any], reference: Mapping[str, Any]) -> Dict[str, Any]:
    reference_isbns = {
        _clean_isbn(value)
        for key, value in (reference.get("identifiers") or {}).items()
        if "isbn" in str(key).lower() and _clean_isbn(value)
    }
    result_isbns = _identifier_values(record)
    if reference_isbns and result_isbns and reference_isbns.intersection(result_isbns):
        score = 1.0
        reason = "ISBN exact match"
    else:
        reference_title = str(reference.get("title") or "")[:500]
        title_score = normalized_levenshtein_similarity(reference_title, str(record.get("title") or "")[:500])
        reference_authors = [str(author)[:200] for author in reference.get("authors") or [] if author][:8]
        result_authors = [str(author)[:200] for author in record.get("authors") or [] if author][:8]
        author_score, all_authors = author_list_similarity(reference_authors, result_authors)
        if reference_authors:
            score = (title_score * 0.72) + (author_score * 0.28)
            reason = "title {:.0%}; {} {:.0%}".format(
                title_score,
                "authors" if all_authors else "author similarity",
                author_score,
            )
        else:
            score = title_score
            reason = "title {:.0%}".format(title_score)

        provider_score = record.get("confidence_score")
        if isinstance(provider_score, (int, float)):
            score = (score * 0.85) + (max(0.0, min(1.0, float(provider_score))) * 0.15)

    record["confidence_score"] = round(max(0.0, min(1.0, score)), 4)
    record["match_reason"] = reason
    return record


def _dedupe_key(record: Mapping[str, Any]) -> str:
    isbns = sorted(_identifier_values(record))
    if isbns:
        return "isbn:" + isbns[0]
    title = normalize_string(str(record.get("title") or ""))
    authors = sorted(normalize_string(str(author)) for author in record.get("authors") or [] if author)
    return "book:{}:{}".format(title, "|".join(authors))


class MetadataSearchService:
    """Run provider searches without allowing slow providers to hold the HTTP request open."""

    def __init__(
        self,
        executor: concurrent.futures.Executor = _EXECUTOR,
        cache_ttl_seconds: float = 600.0,
        negative_cache_ttl_seconds: float = 60.0,
    ):
        self._executor = executor
        self._cache = _TTLCache()
        self._cache_ttl_seconds = cache_ttl_seconds
        self._negative_cache_ttl_seconds = negative_cache_ttl_seconds

    @staticmethod
    def _execute(call: Callable[[str, str, str], Optional[Iterable[Any]]], query: str, cover: str, locale: str) -> List[Dict[str, Any]]:
        return [_record_to_dict(record) for record in (call(query, cover, locale) or []) if record]

    def search(
        self,
        provider_calls: Sequence[ProviderCall],
        queries: Sequence[str],
        generic_cover: str,
        locale: str,
        reference: Mapping[str, Any],
        deadline_seconds: float = 6.0,
        max_results: int = 30,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        started = time.monotonic()
        deadline = started + max(0.05, deadline_seconds)
        results: List[Dict[str, Any]] = []
        pending: Dict[concurrent.futures.Future, Tuple[str, Tuple[str, str, str], float]] = {}
        provider_timings: Dict[str, float] = {}
        failed: Dict[str, str] = {}
        cache_hits = 0

        unique_queries = []
        seen_queries = set()
        for query in queries:
            normalized = " ".join(str(query or "").split())
            key = normalized.casefold()
            if normalized and key not in seen_queries:
                unique_queries.append(normalized[:300])
                seen_queries.add(key)
            # A copied Flask request context may only be used by one provider
            # task at a time. The AI places its strongest query first, so one
            # bounded query per provider is both faster and context-safe.
            if len(unique_queries) >= 1:
                break

        for provider_id, call in provider_calls:
            for query in unique_queries:
                cache_key = (provider_id, query.casefold(), str(locale))
                cached = self._cache.get(cache_key)
                if cached is not None:
                    cache_hits += 1
                    results.extend(cached)
                    continue
                submitted = time.monotonic()
                future = self._executor.submit(self._execute, call, query, generic_cover, str(locale))
                pending[future] = (provider_id, cache_key, submitted)

        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done, _ = concurrent.futures.wait(
                tuple(pending), timeout=remaining, return_when=concurrent.futures.FIRST_COMPLETED
            )
            if not done:
                break
            for future in done:
                provider_id, cache_key, submitted = pending.pop(future)
                provider_timings[provider_id] = round(time.monotonic() - submitted, 3)
                try:
                    provider_results = future.result()
                except Exception as exc:
                    failed[provider_id] = type(exc).__name__
                    provider_results = []
                ttl = self._cache_ttl_seconds if provider_results else self._negative_cache_ttl_seconds
                self._cache.put(cache_key, provider_results, ttl)
                results.extend(provider_results)

        timed_out = sorted({provider_id for provider_id, _, _ in pending.values()})
        for future in pending:
            future.cancel()

        best_by_key: Dict[str, Dict[str, Any]] = {}
        for record in results:
            ranked = _rank_record(record, reference)
            key = _dedupe_key(ranked)
            previous = best_by_key.get(key)
            if previous is None or ranked["confidence_score"] > previous["confidence_score"]:
                best_by_key[key] = ranked

        ranked_results = sorted(
            best_by_key.values(),
            key=lambda item: (-float(item.get("confidence_score") or 0.0), str(item.get("title") or "").casefold()),
        )[:max_results]
        telemetry = {
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "cache_hits": cache_hits,
            "provider_timings": provider_timings,
            "failed": failed,
            "timed_out": timed_out,
        }
        return ranked_results, telemetry


metadata_search_service = MetadataSearchService()
