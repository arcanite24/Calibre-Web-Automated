"""Application services that coordinate source adapters without Flask state."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

from .exceptions import ExternalSourceError
from .models import SearchRequest
from .registry import SourceRegistry


@dataclass(frozen=True)
class SourceSearchFailure:
    source_id: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"source_id": self.source_id, "code": self.code, "message": self.message}


def search_sources(
    registry: SourceRegistry,
    source_ids: list[str],
    request: SearchRequest,
    *,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Search enabled adapters concurrently and preserve partial successes."""
    unique_source_ids = list(dict.fromkeys(source_ids))
    if not unique_source_ids:
        raise ValueError("Select at least one external source")
    if len(unique_source_ids) > 10:
        raise ValueError("No more than 10 sources may be searched at once")

    adapters = []
    failures: list[SourceSearchFailure] = []
    for source_id in unique_source_ids:
        try:
            adapters.append(registry.get(source_id))
        except KeyError:
            failures.append(SourceSearchFailure(source_id, "source_disabled", "Source is disabled or unavailable"))

    pages = []
    if adapters:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(adapters)), thread_name_prefix="source-search") as pool:
            futures = {pool.submit(adapter.search, request): adapter for adapter in adapters}
            for future in as_completed(futures):
                adapter = futures[future]
                try:
                    pages.append(future.result())
                except ExternalSourceError as exc:
                    failures.append(SourceSearchFailure(adapter.descriptor.id, exc.code, str(exc)))
                except Exception:
                    failures.append(
                        SourceSearchFailure(
                            adapter.descriptor.id,
                            "source_error",
                            "Source search failed unexpectedly",
                        )
                    )

    pages.sort(key=lambda page: unique_source_ids.index(page.source_id))
    failures.sort(key=lambda failure: unique_source_ids.index(failure.source_id))
    return {
        "query": request.query,
        "sources": [page.to_dict() for page in pages],
        "failures": [failure.to_dict() for failure in failures],
    }
