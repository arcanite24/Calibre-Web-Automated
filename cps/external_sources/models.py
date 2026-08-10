"""Normalized data contracts shared by source adapters and the CWA UI."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


@dataclass(frozen=True)
class SourceDescriptor:
    id: str
    name: str
    version: str
    capabilities: tuple[str, ...]
    requires_authentication: bool = False
    default_timeout_seconds: float = 15.0
    default_rate_limit_seconds: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["capabilities"] = list(self.capabilities)
        return data


@dataclass(frozen=True)
class SourceHealth:
    available: bool
    message: str = ""
    latency_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Contributor:
    name: str
    role: str = "author"

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class SearchRequest:
    query: str
    page: int = 1
    page_size: int = 20
    language: str | None = None
    formats: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        normalized_query = " ".join(self.query.split())
        if len(normalized_query) < 2:
            raise ValueError("Search query must contain at least two characters")
        if len(normalized_query) > 200:
            raise ValueError("Search query must not exceed 200 characters")
        if self.page < 1:
            raise ValueError("Search page must be at least 1")
        if not 1 <= self.page_size <= 50:
            raise ValueError("Search page size must be between 1 and 50")
        object.__setattr__(self, "query", normalized_query)
        object.__setattr__(self, "formats", tuple(item.lower() for item in self.formats))


@dataclass(frozen=True)
class SearchResult:
    source_id: str
    source_item_id: str
    canonical_url: str
    title: str
    contributors: tuple[Contributor, ...] = ()
    language: str | None = None
    description: str | None = None
    publication_year: int | None = None
    tags: tuple[str, ...] = ()
    series: str | None = None
    cover_url: str | None = None
    formats: tuple[str, ...] = ()
    available: bool = True
    revision: str | None = None
    identifiers: dict[str, str] = field(default_factory=dict)

    @property
    def authors(self) -> tuple[str, ...]:
        return tuple(item.name for item in self.contributors if item.role == "author")

    @property
    def comparison_key(self) -> str:
        authors = " ".join(self.authors)
        return " ".join(f"{self.title} {authors}".casefold().split())

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["contributors"] = [item.to_dict() for item in self.contributors]
        data["tags"] = list(self.tags)
        data["formats"] = list(self.formats)
        data["authors"] = list(self.authors)
        data["comparison_key"] = self.comparison_key
        return data


@dataclass(frozen=True)
class SearchPage:
    source_id: str
    results: tuple[SearchResult, ...]
    page: int
    page_size: int
    total: int | None = None
    has_more: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "results": [result.to_dict() for result in self.results],
            "page": self.page,
            "page_size": self.page_size,
            "total": self.total,
            "has_more": self.has_more,
        }


class AcquisitionType(str, Enum):
    MAGNET = "magnet"
    HTTP = "http"
    OPDS = "opds"


@dataclass(frozen=True)
class AcquisitionDescriptor:
    type: AcquisitionType
    source_id: str
    source_item_id: str
    uri: str
    expected_format: str | None = None
    expected_name: str | None = None
    expected_size: int | None = None

    def to_dict(self, include_uri: bool = False) -> dict[str, Any]:
        data = asdict(self)
        data["type"] = self.type.value
        if not include_uri:
            data.pop("uri", None)
        return data
