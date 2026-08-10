"""External catalog source framework for Calibre-Web Automated."""

from .base import SourceAdapter
from .models import (
    AcquisitionDescriptor,
    AcquisitionType,
    Contributor,
    SearchPage,
    SearchRequest,
    SearchResult,
    SourceDescriptor,
    SourceHealth,
)
from .registry import SourceRegistry, source_registry

__all__ = [
    "AcquisitionDescriptor",
    "AcquisitionType",
    "Contributor",
    "SearchPage",
    "SearchRequest",
    "SearchResult",
    "SourceAdapter",
    "SourceDescriptor",
    "SourceHealth",
    "SourceRegistry",
    "source_registry",
]
