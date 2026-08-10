from cps.metadata_provider.openlibrary import OpenLibrary


class _Response:
    def raise_for_status(self):
        return None

    def json(self):
        return {
            "docs": [{
                "key": "/works/OL123W",
                "title": "Diaspora",
                "author_name": ["Greg Egan"],
                "first_publish_year": 1997,
                "isbn": ["9780061052811"],
                "publisher": ["Eos"],
                "language": ["eng"],
                "cover_i": 42,
                "subject": ["Science fiction"],
            }]
        }


def test_openlibrary_search_maps_public_api_results(monkeypatch):
    captured = {}

    def fake_get(url, **kwargs):
        captured.update(url=url, **kwargs)
        return _Response()

    monkeypatch.setattr("cps.metadata_provider.openlibrary.requests.get", fake_get)
    result = OpenLibrary().search("Diaspora Greg Egan", "generic.svg", "en")[0]

    assert captured["params"]["limit"] == 12
    assert captured["timeout"] == (3.05, 5)
    assert result.title == "Diaspora"
    assert result.authors == ["Greg Egan"]
    assert result.identifiers["isbn"] == "9780061052811"
    assert result.url == "https://openlibrary.org/works/OL123W"
