import json
import time
import zipfile

import pytest

from cps.metadata_ai import BookExcerpt, MetadataAIUnavailable, OpenRouterMetadataClient, extract_book_excerpt


def _write_epub(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?>
            <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles><rootfile full-path="OPS/content.opf"/></rootfiles>
            </container>""",
        )
        archive.writestr(
            "OPS/content.opf",
            """<package xmlns="http://www.idpf.org/2007/opf">
              <manifest>
                <item id="front" href="front.xhtml" media-type="application/xhtml+xml"/>
                <item id="body" href="body.xhtml" media-type="application/xhtml+xml"/>
                <item id="back" href="back.xhtml" media-type="application/xhtml+xml"/>
              </manifest>
              <spine><itemref idref="front"/><itemref idref="body"/><itemref idref="back"/></spine>
            </package>""",
        )
        archive.writestr("OPS/front.xhtml", "<html><body><h1>Example Book</h1><p>By Ada Author</p></body></html>")
        archive.writestr("OPS/body.xhtml", "<html><body>" + ("A long chapter. " * 20) + "</body></html>")
        archive.writestr("OPS/back.xhtml", "<html><body><p>Copyright Example Press 2025.</p></body></html>")


def test_epub_extractor_uses_spine_and_returns_only_bounded_text(tmp_path):
    path = tmp_path / "book.epub"
    _write_epub(path)

    excerpt = extract_book_excerpt(path)

    assert excerpt.format == "epub"
    assert "Example Book" in excerpt.first
    assert len(excerpt.first) <= 8000
    assert len(excerpt.last) <= 4000
    assert len(excerpt.digest) == 64


class _FakeResponse:
    def __init__(self, result):
        self._result = result

    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": json.dumps(self._result)}}]}


def test_openrouter_client_uses_strict_schema_privacy_routing_and_cache(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-key")
    monkeypatch.setenv("OPENROUTER_METADATA_MODEL", "deepseek/deepseek-v4-flash")
    calls = []
    result = {
        "title": "Example Book",
        "authors": ["Ada Author"],
        "isbn_10": None,
        "isbn_13": "9780000000002",
        "publisher": "Example Press",
        "published_year": 2025,
        "language": "eng",
        "series": None,
        "series_index": None,
        "queries": ["Example Book Ada Author"],
        "confidence": 0.97,
        "evidence": "Title and author appear on the title page.",
    }

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return _FakeResponse(result)

    client = OpenRouterMetadataClient(post=fake_post)
    excerpt = BookExcerpt("epub", "Example Book by Ada Author", "Example Press", "abc123")
    first = client.infer(excerpt, {"title": "Example", "authors": []})
    second = client.infer(excerpt, {"title": "Example", "authors": []})

    assert first == second
    assert len(calls) == 1
    payload = calls[0][1]["json"]
    assert payload["model"] == "deepseek/deepseek-v4-flash"
    assert payload["reasoning"] == {"enabled": False, "exclude": True}
    assert payload["provider"] == {"require_parameters": True, "data_collection": "deny", "zdr": True}
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert calls[0][1]["headers"]["Authorization"].startswith("Bearer ")
    assert calls[0][1]["timeout"][0] == pytest.approx(3.05)


def test_openrouter_client_enforces_hard_subprocess_deadline(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-key")
    monkeypatch.setenv("CWA_METADATA_AI_TIMEOUT_SECONDS", "2")
    worker = tmp_path / "slow_worker.py"
    worker.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")
    client = OpenRouterMetadataClient(worker_path=worker)
    excerpt = BookExcerpt("epub", "Example Book", "Example Press", "slow")

    started = time.monotonic()
    with pytest.raises(MetadataAIUnavailable, match="wall-clock deadline"):
        client.infer(excerpt, {"title": "Example", "authors": []})

    assert time.monotonic() - started < 3
