"""ePubLibre public catalog adapter.

The adapter intentionally owns every site-specific URL and parser rule.  It
does not enqueue downloads or write to the CWA ingest directory.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections.abc import Callable
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag

from .base import SourceAdapter
from .exceptions import (
    SourceAcquisitionUnavailableError,
    SourceItemNotFoundError,
    SourceParseError,
    SourceUnavailableError,
    UnsafeSourceResponseError,
)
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


class EpublibreAdapter(SourceAdapter):
    descriptor = SourceDescriptor(
        id="epublibre",
        name="ePubLibre",
        version="1",
        capabilities=("search", "detail", "cover", "magnet"),
        requires_authentication=False,
        default_timeout_seconds=15.0,
        default_rate_limit_seconds=1.0,
    )

    _ALLOWED_HOSTS = frozenset({"epublibre.org", "www.epublibre.org"})
    _ITEM_PATH = re.compile(r"^/libro/detalle/(?P<id>[0-9]+)/*$")
    _SAFE_ITEM_ID = re.compile(r"^[0-9]{1,12}$")

    def __init__(
        self,
        *,
        base_url: str = "https://epublibre.org",
        session: requests.Session | None = None,
        timeout_seconds: float | None = None,
        rate_limit_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.timeout_seconds = timeout_seconds or self.descriptor.default_timeout_seconds
        self.rate_limit_seconds = (
            self.descriptor.default_rate_limit_seconds
            if rate_limit_seconds is None
            else max(0.0, rate_limit_seconds)
        )
        self._clock = clock
        self._sleeper = sleeper
        self._request_lock = threading.Lock()
        self._last_request_at = 0.0
        self.session.headers.setdefault(
            "User-Agent",
            "Calibre-Web-Automated external-source adapter/1 (+https://github.com/arcanite24/Calibre-Web-Automated)",
        )
        self.session.headers.setdefault("Accept", "text/html,application/xhtml+xml")
        self._validate_http_url(self.base_url)

    def health_check(self) -> SourceHealth:
        started = self._clock()
        try:
            self._request("GET", "/inicio/index")
        except (SourceUnavailableError, UnsafeSourceResponseError) as exc:
            return SourceHealth(False, str(exc), int((self._clock() - started) * 1000))
        return SourceHealth(True, "Available", int((self._clock() - started) * 1000))

    def search(self, request: SearchRequest) -> SearchPage:
        landing = self._request("GET", "/catalogo/index")
        landing_soup = BeautifulSoup(landing.text, "html.parser")
        csrf_field = landing_soup.select_one('input[type="hidden"][name]')
        if csrf_field is None or not csrf_field.get("value"):
            raise SourceParseError("ePubLibre did not provide a catalog search token")

        token_name = str(csrf_field.get("name"))
        if "csrf" not in token_name.casefold():
            csrf_field = landing_soup.select_one('input[type="hidden"][name*="csrf" i]')
            if csrf_field is None or not csrf_field.get("name") or not csrf_field.get("value"):
                raise SourceParseError("ePubLibre catalog search token was not recognized")
            token_name = str(csrf_field.get("name"))

        response = self._request(
            "POST",
            "/catalogo/index",
            data={token_name: str(csrf_field.get("value")), "bus": request.query},
        )
        all_results = self._parse_search_results(response.text)
        filtered = tuple(
            result
            for result in all_results
            if (not request.language or (result.language or "").casefold() == request.language.casefold())
            and (not request.formats or set(request.formats).intersection(result.formats))
        )
        start = (request.page - 1) * request.page_size
        end = start + request.page_size
        page_results = filtered[start:end]
        return SearchPage(
            source_id=self.descriptor.id,
            results=page_results,
            page=request.page,
            page_size=request.page_size,
            total=len(filtered),
            has_more=end < len(filtered),
        )

    def get_item(self, source_item_id: str) -> SearchResult:
        item_id = self._validate_item_id(source_item_id)
        response = self._request("GET", f"/libro/detalle/{item_id}")
        return self._parse_detail(response.text, response.url, item_id)

    def resolve(self, source_item_id: str) -> AcquisitionDescriptor:
        item_id = self._validate_item_id(source_item_id)
        response = self._request("GET", f"/libro/detalle/{item_id}")
        soup = BeautifulSoup(response.text, "html.parser")
        magnet_link = soup.select_one('a[href^="magnet:"]')
        if magnet_link is None:
            raise SourceAcquisitionUnavailableError("This ePubLibre item has no available magnet acquisition")
        magnet_uri = str(magnet_link.get("href", "")).strip()
        parsed = urlparse(magnet_uri)
        query = parse_qs(parsed.query)
        exact_topics = query.get("xt", [])
        if (
            parsed.scheme != "magnet"
            or not any(topic.casefold().startswith("urn:btih:") for topic in exact_topics)
            or len(magnet_uri) > 8192
        ):
            raise UnsafeSourceResponseError("ePubLibre returned an invalid magnet acquisition")
        expected_name = query.get("dn", [None])[0]
        return AcquisitionDescriptor(
            type=AcquisitionType.MAGNET,
            source_id=self.descriptor.id,
            source_item_id=item_id,
            uri=magnet_uri,
            expected_format="epub",
            expected_name=expected_name,
        )

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        target = path if urlparse(path).scheme else urljoin(f"{self.base_url}/", path.lstrip("/"))
        self._validate_http_url(target)
        with self._request_lock:
            elapsed = self._clock() - self._last_request_at
            delay = self.rate_limit_seconds - elapsed
            if self._last_request_at and delay > 0:
                self._sleeper(delay)
            try:
                response = self.session.request(
                    method,
                    target,
                    timeout=(5.0, self.timeout_seconds),
                    allow_redirects=True,
                    **kwargs,
                )
            except requests.RequestException as exc:
                raise SourceUnavailableError("ePubLibre is currently unavailable") from exc
            finally:
                self._last_request_at = self._clock()
        self._validate_http_url(response.url)
        if response.status_code == 404:
            raise SourceItemNotFoundError("The ePubLibre item was not found")
        if response.status_code >= 400:
            raise SourceUnavailableError(f"ePubLibre returned HTTP {response.status_code}")
        if "html" not in response.headers.get("Content-Type", "text/html").casefold():
            raise UnsafeSourceResponseError("ePubLibre returned an unexpected response type")
        return response

    def _validate_http_url(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or (parsed.hostname or "").casefold() not in self._ALLOWED_HOSTS:
            raise UnsafeSourceResponseError("ePubLibre redirected outside its allowed HTTPS hosts")
        if parsed.username or parsed.password:
            raise UnsafeSourceResponseError("Source URLs may not contain credentials")

    def _validate_item_id(self, source_item_id: str) -> str:
        item_id = str(source_item_id).strip()
        if not self._SAFE_ITEM_ID.fullmatch(item_id):
            raise SourceItemNotFoundError("Invalid ePubLibre item ID")
        return item_id

    def _parse_search_results(self, html: str) -> tuple[SearchResult, ...]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[SearchResult] = []
        seen: set[str] = set()
        for link in soup.select('a[href*="/libro/detalle/"]'):
            href = urljoin(f"{self.base_url}/", str(link.get("href", "")))
            parsed = urlparse(href)
            match = self._ITEM_PATH.match(parsed.path)
            if not match or match.group("id") in seen:
                continue
            try:
                self._validate_http_url(href)
            except UnsafeSourceResponseError:
                # Ignore untrusted links embedded in an otherwise valid result
                # page. They must never become canonical item URLs.
                continue
            item_id = match.group("id")
            card = self._find_result_container(link)
            title = self._first_text(link, ("h1", "[data-title]", ".titulo", ".title"))
            if not title:
                title = self._first_text(card, ("h1", "[data-title]", ".titulo", ".title"))
            if not title:
                continue
            author = self._first_text(card, ("h2", ".autor", ".author"))
            cover = self._first_image_url(card)
            results.append(
                SearchResult(
                    source_id=self.descriptor.id,
                    source_item_id=item_id,
                    canonical_url=href,
                    title=title,
                    contributors=(Contributor(author),) if author else (),
                    cover_url=cover,
                    formats=("epub",),
                    available=True,
                )
            )
            seen.add(item_id)
        return tuple(results)

    def _parse_detail(self, html: str, response_url: str, item_id: str) -> SearchResult:
        soup = BeautifulSoup(html, "html.parser")
        title = self._meta_content(soup, "og:title") or self._first_text(
            soup, ("main h1", ".titulo h1", ".titulo", "h1")
        )
        if not title and soup.title:
            title = re.sub(r"^epublibre\s*-\s*", "", soup.title.get_text(" ", strip=True), flags=re.I)
        if not title:
            raise SourceParseError("ePubLibre detail page did not contain a title")

        contributors: list[Contributor] = []
        for link in soup.select('a[href*="/autor/index/"]'):
            name = self._clean_text(link.get_text(" ", strip=True))
            if name and name not in {item.name for item in contributors}:
                contributors.append(Contributor(name))

        detail_values = self._labelled_values(soup)
        language = detail_values.get("idioma")
        revision = detail_values.get("revisión") or detail_values.get("revision")
        available = detail_values.get("estado", "disponible").casefold() == "disponible"
        publication_year = self._parse_year(
            detail_values.get("publicado en") or detail_values.get("año") or detail_values.get("ano")
        )
        description = self._meta_content(soup, "description")
        cover = self._meta_content(soup, "og:image") or self._first_image_url(soup)
        canonical_url = f"{self.base_url}/libro/detalle/{item_id}"
        self._validate_http_url(response_url)
        self._validate_http_url(canonical_url)
        return SearchResult(
            source_id=self.descriptor.id,
            source_item_id=item_id,
            canonical_url=canonical_url,
            title=title,
            contributors=tuple(contributors),
            language=language,
            description=description,
            publication_year=publication_year,
            cover_url=cover,
            formats=("epub",),
            available=available,
            revision=revision,
        )

    @staticmethod
    def _find_result_container(link: Tag) -> Tag:
        for parent_name in ("article", "li", "td", "div"):
            parent = link.find_parent(parent_name)
            if parent is not None:
                return parent
        return link

    def _first_image_url(self, container: Tag | BeautifulSoup) -> str | None:
        image = container.select_one("img[src]")
        if image is None:
            return None
        value = urljoin(f"{self.base_url}/", str(image.get("src", "")))
        try:
            self._validate_http_url(value)
        except UnsafeSourceResponseError:
            return None
        return value

    @staticmethod
    def _first_text(container: Tag | BeautifulSoup, selectors: tuple[str, ...]) -> str | None:
        for selector in selectors:
            element = container.select_one(selector)
            if element is not None:
                value = EpublibreAdapter._clean_text(element.get("data-title") or element.get_text(" ", strip=True))
                if value:
                    return value
        return None

    @staticmethod
    def _meta_content(soup: BeautifulSoup, name: str) -> str | None:
        element = soup.select_one(f'meta[property="{name}"], meta[name="{name}"]')
        if element is None:
            return None
        return EpublibreAdapter._clean_text(element.get("content", "")) or None

    @staticmethod
    def _labelled_values(soup: BeautifulSoup) -> dict[str, str]:
        values: dict[str, str] = {}
        for row in soup.select("tr"):
            cells = row.select(":scope > th, :scope > td")
            for index in range(0, len(cells) - 1, 2):
                label = EpublibreAdapter._clean_text(cells[index].get_text(" ", strip=True)).rstrip(":").casefold()
                value = EpublibreAdapter._clean_text(cells[index + 1].get_text(" ", strip=True))
                if label and value:
                    values[label] = value
        return values

    @staticmethod
    def _parse_year(value: str | None) -> int | None:
        if not value:
            return None
        match = re.search(r"\b([12][0-9]{3})\b", value)
        return int(match.group(1)) if match else None

    @staticmethod
    def _clean_text(value: str) -> str:
        return " ".join(unicodedata.normalize("NFC", value).split())
