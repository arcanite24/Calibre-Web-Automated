"""Abstract interface implemented by every external catalog source."""

from __future__ import annotations

from abc import ABC, abstractmethod

from .models import (
    AcquisitionDescriptor,
    SearchPage,
    SearchRequest,
    SearchResult,
    SourceDescriptor,
    SourceHealth,
)


class SourceAdapter(ABC):
    descriptor: SourceDescriptor

    @abstractmethod
    def health_check(self) -> SourceHealth:
        raise NotImplementedError

    @abstractmethod
    def search(self, request: SearchRequest) -> SearchPage:
        raise NotImplementedError

    @abstractmethod
    def get_item(self, source_item_id: str) -> SearchResult:
        raise NotImplementedError

    @abstractmethod
    def resolve(self, source_item_id: str) -> AcquisitionDescriptor:
        raise NotImplementedError
