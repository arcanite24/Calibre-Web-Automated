import concurrent.futures
import time

from cps.metadata_search_service import MetadataSearchService


def _record(title="Diaspora", authors=None, source_id="test", isbn=None):
    identifiers = {"isbn": isbn} if isbn else {}
    return {
        "id": title,
        "title": title,
        "authors": authors or ["Greg Egan"],
        "url": "https://example.test/book",
        "source": {"id": source_id, "description": source_id, "link": "https://example.test/"},
        "identifiers": identifiers,
    }


def test_search_returns_at_deadline_without_waiting_for_slow_provider():
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    service = MetadataSearchService(executor=executor, cache_ttl_seconds=60)

    def slow_provider(query, cover, locale):
        time.sleep(0.4)
        return [_record()]

    started = time.monotonic()
    results, telemetry = service.search(
        [("slow", slow_provider)], ["Diaspora Greg Egan"], "cover", "en",
        {"title": "Diaspora", "authors": ["Greg Egan"], "identifiers": {}},
        deadline_seconds=0.05,
    )
    elapsed = time.monotonic() - started
    executor.shutdown(wait=False, cancel_futures=True)

    assert elapsed < 0.2
    assert results == []
    assert telemetry["timed_out"] == ["slow"]


def test_search_caches_provider_results_and_deduplicates_by_isbn():
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    service = MetadataSearchService(executor=executor, cache_ttl_seconds=60)
    calls = {"count": 0}

    def provider(query, cover, locale):
        calls["count"] += 1
        return [
            _record("Diáspora", ["Greg Egan"], "one", "9788445001374"),
            _record("Diaspora", ["Greg Egan"], "two", "978-84-450-0137-4"),
        ]

    args = (
        [("provider", provider)], ["Diaspora Greg Egan"], "cover", "en",
        {"title": "Diáspora", "authors": ["Greg Egan"], "identifiers": {"isbn": "9788445001374"}},
    )
    first, _ = service.search(*args, deadline_seconds=1)
    second, telemetry = service.search(*args, deadline_seconds=1)
    executor.shutdown(wait=True)

    assert calls["count"] == 1
    assert len(first) == 1
    assert first[0]["confidence_score"] == 1.0
    assert first[0]["match_reason"] == "ISBN exact match"
    assert second == first
    assert telemetry["cache_hits"] == 1


def test_search_ranks_title_and_author_matches_first():
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    service = MetadataSearchService(executor=executor)

    def provider(query, cover, locale):
        return [
            _record("Diaspora", ["Greg Egan"]),
            _record("The Diaspora", ["Someone Else"]),
            _record("Completely Different", ["Greg Egan"]),
        ]

    results, _ = service.search(
        [("provider", provider)], ["Diaspora Greg Egan"], "cover", "en",
        {"title": "Diaspora", "authors": ["Greg Egan"], "identifiers": {}},
        deadline_seconds=1,
    )
    executor.shutdown(wait=True)

    assert results[0]["title"] == "Diaspora"
    assert results[0]["authors"] == ["Greg Egan"]
    assert results[0]["confidence_score"] == 1.0
