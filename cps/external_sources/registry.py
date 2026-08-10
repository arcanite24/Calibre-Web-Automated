"""Thread-safe registry of configured external source adapters."""

from __future__ import annotations

from threading import RLock

from .base import SourceAdapter


class SourceRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, SourceAdapter] = {}
        self._enabled: set[str] = set()
        self._lock = RLock()

    def register(self, adapter: SourceAdapter, *, enabled: bool = False) -> None:
        source_id = adapter.descriptor.id
        if not source_id or not source_id.replace("_", "").replace("-", "").isalnum():
            raise ValueError("Source IDs may contain only letters, numbers, hyphens, and underscores")
        with self._lock:
            if source_id in self._adapters:
                raise ValueError(f"Source adapter already registered: {source_id}")
            self._adapters[source_id] = adapter
            if enabled:
                self._enabled.add(source_id)

    def unregister(self, source_id: str) -> None:
        with self._lock:
            self._adapters.pop(source_id, None)
            self._enabled.discard(source_id)

    def enable(self, source_id: str) -> None:
        with self._lock:
            if source_id not in self._adapters:
                raise KeyError(source_id)
            self._enabled.add(source_id)

    def disable(self, source_id: str) -> None:
        with self._lock:
            self._enabled.discard(source_id)

    def get(self, source_id: str, *, require_enabled: bool = True) -> SourceAdapter:
        with self._lock:
            adapter = self._adapters.get(source_id)
            if adapter is None or (require_enabled and source_id not in self._enabled):
                raise KeyError(source_id)
            return adapter

    def list(self, *, enabled_only: bool = True) -> tuple[SourceAdapter, ...]:
        with self._lock:
            source_ids = sorted(self._enabled if enabled_only else self._adapters)
            return tuple(self._adapters[source_id] for source_id in source_ids)

    def clear(self) -> None:
        with self._lock:
            self._adapters.clear()
            self._enabled.clear()


source_registry = SourceRegistry()
