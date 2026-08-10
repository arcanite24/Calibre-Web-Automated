from __future__ import annotations

from dataclasses import dataclass
import inspect

import pytest
import requests
from werkzeug.exceptions import Forbidden

from cps.external_sources import SearchRequest, SourceRegistry
from cps.external_sources.base import SourceAdapter
from cps.external_sources.epublibre import EpublibreAdapter
from cps.external_sources.exceptions import SourceItemNotFoundError, SourceUnavailableError, UnsafeSourceResponseError
from cps.external_sources.models import AcquisitionType, SearchPage, SearchResult, SourceDescriptor, SourceHealth
from cps.external_sources.service import search_sources
from cps.external_sources import routes


SEARCH_FORM_HTML = """
<!doctype html>
<html><body>
  <form method="post" action="/catalogo/index">
    <input type="hidden" name="csrf_test_name" value="test-token">
    <input name="bus">
  </form>
</body></html>
"""

SEARCH_RESULTS_HTML = """
<!doctype html>
<html><body>
  <article class="book-card">
    <a href="https://www.epublibre.org/libro/detalle/101">
      <h2>Autora Uno</h2><h1>El primer libro</h1>
      <img src="/covers/101.jpg">
    </a>
  </article>
  <article class="book-card">
    <a href="/libro/detalle/202"><h2>Autor Dos</h2><h1>Segundo libro</h1></a>
    <a href="/libro/detalle/202">duplicate presentation link</a>
  </article>
  <a href="https://attacker.invalid/libro/detalle/303"><h1>Unsafe</h1></a>
</body></html>
"""

DETAIL_HTML = """
<!doctype html>
<html><head>
  <meta property="og:title" content="El primer libro">
  <meta property="og:image" content="https://epublibre.org/covers/101.jpg">
  <meta name="description" content="A fixture description.">
</head><body>
  <a href="/autor/index/8">Autora Uno</a>
  <table>
    <tr><td>Revisión:</td><td>2.1</td><td>Estado:</td><td>Disponible</td></tr>
    <tr><td>Publicado en:</td><td>1999</td><td>Idioma:</td><td>Español</td></tr>
  </table>
  <a href="magnet:?xt=urn:btih:0123456789ABCDEF0123456789ABCDEF01234567&amp;dn=El_primer_libro">
    Descargar (magnet link)
  </a>
</body></html>
"""


@dataclass
class FakeResponse:
    text: str
    url: str = "https://epublibre.org/catalogo/index"
    status_code: int = 200
    content_type: str = "text/html; charset=UTF-8"

    @property
    def headers(self):
        return {"Content-Type": self.content_type}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ExampleAdapter(SourceAdapter):
    descriptor = SourceDescriptor("example", "Example", "1", ("search",))

    def health_check(self):
        return SourceHealth(True)

    def search(self, request):
        return SearchPage("example", (), request.page, request.page_size)

    def get_item(self, source_item_id):
        return SearchResult("example", source_item_id, "https://example.test/1", "Example")

    def resolve(self, source_item_id):
        raise NotImplementedError


class FailingAdapter(ExampleAdapter):
    descriptor = SourceDescriptor("failing", "Failing", "1", ("search",))

    def search(self, request):
        raise SourceUnavailableError("Temporarily unavailable")


def make_adapter(*responses):
    session = FakeSession(responses)
    return EpublibreAdapter(session=session, rate_limit_seconds=0), session


def test_search_request_normalizes_and_validates():
    request = SearchRequest("  cien   años  ", page=2, page_size=10, formats=("EPUB",))
    assert request.query == "cien años"
    assert request.formats == ("epub",)

    with pytest.raises(ValueError):
        SearchRequest("x")
    with pytest.raises(ValueError):
        SearchRequest("valid", page_size=51)


def test_registry_requires_explicit_enablement():
    registry = SourceRegistry()
    adapter = ExampleAdapter()
    registry.register(adapter)

    assert registry.list() == ()
    with pytest.raises(KeyError):
        registry.get("example")

    registry.enable("example")
    assert registry.get("example") is adapter
    assert registry.list() == (adapter,)

    with pytest.raises(ValueError):
        registry.register(adapter)


def test_multi_source_search_preserves_partial_results_and_order():
    registry = SourceRegistry()
    registry.register(ExampleAdapter(), enabled=True)
    registry.register(FailingAdapter(), enabled=True)

    result = search_sources(registry, ["failing", "example", "disabled"], SearchRequest("book"))

    assert [page["source_id"] for page in result["sources"]] == ["example"]
    assert [failure["source_id"] for failure in result["failures"]] == ["failing", "disabled"]
    assert result["failures"][0]["code"] == "source_unavailable"
    assert result["failures"][1]["code"] == "source_disabled"


def test_epublibre_search_uses_csrf_session_and_normalizes_results():
    adapter, session = make_adapter(
        FakeResponse(SEARCH_FORM_HTML),
        FakeResponse(SEARCH_RESULTS_HTML),
    )

    page = adapter.search(SearchRequest("libro"))

    assert page.total == 2
    assert [item.source_item_id for item in page.results] == ["101", "202"]
    assert page.results[0].title == "El primer libro"
    assert page.results[0].authors == ("Autora Uno",)
    assert page.results[0].formats == ("epub",)
    assert session.requests[1][0] == "POST"
    assert session.requests[1][2]["data"] == {"csrf_test_name": "test-token", "bus": "libro"}


def test_epublibre_detail_and_magnet_resolution():
    adapter, _ = make_adapter(
        FakeResponse(DETAIL_HTML, url="https://www.epublibre.org/libro/detalle/101"),
        FakeResponse(DETAIL_HTML, url="https://www.epublibre.org/libro/detalle/101"),
    )

    item = adapter.get_item("101")
    acquisition = adapter.resolve("101")

    assert item.title == "El primer libro"
    assert item.authors == ("Autora Uno",)
    assert item.language == "Español"
    assert item.publication_year == 1999
    assert item.revision == "2.1"
    assert item.available is True
    assert acquisition.type is AcquisitionType.MAGNET
    assert acquisition.expected_format == "epub"
    assert acquisition.expected_name == "El_primer_libro"
    assert "uri" not in acquisition.to_dict()


def test_epublibre_rejects_invalid_item_ids_before_request():
    adapter, session = make_adapter()
    with pytest.raises(SourceItemNotFoundError):
        adapter.get_item("../admin")
    assert session.requests == []


def test_epublibre_rejects_redirect_to_untrusted_host():
    adapter, _ = make_adapter(
        FakeResponse(SEARCH_FORM_HTML, url="https://attacker.invalid/catalogo/index")
    )
    with pytest.raises(UnsafeSourceResponseError):
        adapter.search(SearchRequest("libro"))


def test_epublibre_maps_network_error_to_safe_failure():
    adapter, _ = make_adapter(requests.ConnectionError("private diagnostic"))
    health = adapter.health_check()
    assert health.available is False
    assert "private diagnostic" not in health.message


def test_external_sources_page_renders_enabled_sources_for_authorized_user(monkeypatch):
    class AuthorizedUser:
        def role_external_search(self):
            return True

        def role_external_acquire(self):
            return True

    captured = {}

    def fake_render(template, **context):
        captured.update(context)
        return template

    monkeypatch.setattr(routes, "current_user", AuthorizedUser())
    monkeypatch.setattr(routes, "_source_descriptors", lambda: [{"id": "epublibre", "name": "ePubLibre"}])
    monkeypatch.setattr(routes, "render_title_template", fake_render)
    monkeypatch.setattr(routes, "_", lambda value: value)
    response = inspect.unwrap(routes.index)()

    assert response == "external_sources.html"
    assert captured["sources"] == [{"id": "epublibre", "name": "ePubLibre"}]
    assert captured["acquisition_enabled"] is True


def test_external_sources_page_rejects_user_without_search_permission(monkeypatch):
    class UnauthorizedUser:
        def role_external_search(self):
            return False

    monkeypatch.setattr(routes, "current_user", UnauthorizedUser())
    with pytest.raises(Forbidden):
        routes._require_external_search()
