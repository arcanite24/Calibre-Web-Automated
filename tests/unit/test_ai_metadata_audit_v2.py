# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""Unit tests for the v2 orphan-identification and cover-enrichment additions:
vision payloads, embedded cover extraction, identify merge, sparse detection."""

import base64
import json
import zipfile
from pathlib import Path

import pytest

from cps.ai_metadata_audit import (
    build_identify_prompt,
    build_vision_prompt,
    is_orphan_sparse,
    merge_identifications,
)
from cps.ai_metadata_audit.cover import extract_embedded_cover
from cps.metadata_ai import OpenRouterMetadataClient

# 1x1 transparent PNG
ONE_PX_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _write_epub_with_cover(path: Path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OPS/package.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>""")
        archive.writestr("OPS/package.opf", """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Covered Book</dc:title>
    <dc:creator>Ada Author</dc:creator>
    <meta name="cover" content="cover-image"/>
  </metadata>
  <manifest>
    <item id="cover-image" href="cover.png" media-type="image/png"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>""")
        archive.writestr("OPS/cover.png", ONE_PX_PNG)
        archive.writestr("OPS/ch1.xhtml", "<html><body><p>Some book text.</p></body></html>")


def _write_epub_without_cover(path: Path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OPS/package.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>""")
        archive.writestr("OPS/package.opf", """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>T</dc:title></metadata>
  <manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="ch1"/></spine>
</package>""")
        archive.writestr("OPS/ch1.xhtml", "<html><body><p>Text.</p></body></html>")


@pytest.mark.unit
class TestVisionPayload:
    def test_complete_with_image_sends_content_array_and_privacy_block(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        calls = []

        def fake_post(url, **kwargs):
            calls.append(kwargs)
            return type("R", (), {
                "raise_for_status": lambda self: None,
                "json": lambda self: {"choices": [{"message": {"content": json.dumps({"ok": True})}}]},
            })()

        client = OpenRouterMetadataClient(post=fake_post)
        client.complete("read this cover", {"type": "object", "properties": {}, "required": []}, 300,
                        cache_key_extra=("vision", 1), schema_name="s", timeout=10,
                        model="openai/gpt-5.6-luna", images=[ONE_PX_PNG])
        payload = calls[0]["json"]
        assert payload["model"] == "openai/gpt-5.6-luna"
        # Vision + strict structured output has no provider supporting
        # require_parameters; the block is relaxed for images only.
        assert payload["provider"] == {"require_parameters": False, "data_collection": "deny", "zdr": True}
        assert payload["zdr"] is True
        assert payload["reasoning"] == {"enabled": False, "exclude": True}
        assert payload["response_format"]["json_schema"]["strict"] is True
        user_content = payload["messages"][1]["content"]
        assert isinstance(user_content, list)
        assert user_content[0]["type"] == "text"
        assert user_content[1]["type"] == "image_url"
        assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")

    def test_image_digest_partitions_cache(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        calls = []

        def fake_post(url, **kwargs):
            calls.append(kwargs)
            return type("R", (), {
                "raise_for_status": lambda self: None,
                "json": lambda self: {"choices": [{"message": {"content": json.dumps({"ok": True})}}]},
            })()

        client = OpenRouterMetadataClient(post=fake_post)
        other = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        client.complete("p", {"type": "object", "properties": {}, "required": []}, 100,
                        cache_key_extra=("v", 1), schema_name="s", timeout=10, images=[ONE_PX_PNG])
        client.complete("p", {"type": "object", "properties": {}, "required": []}, 100,
                        cache_key_extra=("v", 1), schema_name="s", timeout=10, images=[other])
        client.complete("p", {"type": "object", "properties": {}, "required": []}, 100,
                        cache_key_extra=("v", 1), schema_name="s", timeout=10, images=[ONE_PX_PNG])
        assert len(calls) == 2  # different image -> different key; same image -> cache hit


@pytest.mark.unit
class TestCoverExtraction:
    def test_epub_with_cover_returns_bytes(self, tmp_path):
        path = tmp_path / "book.epub"
        _write_epub_with_cover(path)
        data = extract_embedded_cover(path)
        assert data is not None
        assert len(data) > 0

    def test_epub_without_cover_returns_none(self, tmp_path):
        path = tmp_path / "book.epub"
        _write_epub_without_cover(path)
        assert extract_embedded_cover(path) is None

    def test_pdf_guarded_when_fitz_missing(self, tmp_path):
        from cps.ai_metadata_audit import cover as cover_module
        if cover_module._FITZ_AVAILABLE:
            pytest.skip("PyMuPDF present; guarded path not exercised")
        path = tmp_path / "book.pdf"
        path.write_bytes(b"%PDF-1.4\n%%EOF")
        assert extract_embedded_cover(path) is None

    def test_unsupported_format_returns_none(self, tmp_path):
        path = tmp_path / "book.txt"
        path.write_text("plain")
        assert extract_embedded_cover(path) is None


@pytest.mark.unit
class TestIdentifyMerge:
    SPARSE = {"title": "", "authors": [], "description": "", "publisher": "", "tags": [], "series": None,
              "series_index": 0, "rating": 0, "published_date": "", "identifiers": {}, "languages": []}

    def test_orphan_sparse_detection(self):
        assert is_orphan_sparse(self.SPARSE) is True
        partial = dict(self.SPARSE, title="Only Title")
        assert is_orphan_sparse(partial) is True
        full = dict(self.SPARSE, title="T", authors=["A"])
        assert is_orphan_sparse(full) is False

    def test_agree_boosts_confidence(self):
        text = {"title": "Real Book", "authors": ["Ada"], "queries": ["Real Book Ada"], "confidence": 0.7,
                "isbn_13": None, "isbn_10": None}
        vision = {"title": "Real Book", "author": "Ada", "is_cover": True, "confidence": 0.9}
        merged = merge_identifications(text, vision)
        assert merged["confidence"] == pytest.approx(0.8)
        assert merged["vision_agrees"] is True
        assert merged["title"] == "Real Book"

    def test_disagree_keeps_text_and_notes(self):
        text = {"title": "Text Title", "authors": ["Ada"], "queries": [], "confidence": 0.5,
                "isbn_13": None, "isbn_10": None}
        vision = {"title": "Cover Title", "author": "Bob", "is_cover": True, "confidence": 0.9}
        merged = merge_identifications(text, vision)
        assert merged["title"] == "Text Title"
        assert merged["confidence"] == pytest.approx(0.5)
        assert "disagrees" in merged["vision_note"]

    def test_not_a_cover_noted(self):
        text = {"title": "T", "authors": ["A"], "queries": [], "confidence": 0.6, "isbn_13": None, "isbn_10": None}
        vision = {"title": None, "author": None, "is_cover": False, "confidence": 0.0}
        merged = merge_identifications(text, vision)
        assert "not a book cover" in merged["vision_note"]

    def test_vision_author_adopted_when_text_empty(self):
        text = {"title": "T", "authors": [], "queries": [], "confidence": 0.6, "isbn_13": None, "isbn_10": None}
        vision = {"title": "T", "author": "Ada Author", "is_cover": True, "confidence": 0.8}
        merged = merge_identifications(text, vision)
        assert merged["authors"] == ["Ada Author"]

    def test_isbn_identifiers(self):
        text = {"title": "T", "authors": ["A"], "queries": [], "confidence": 0.6,
                "isbn_13": "9783161484100", "isbn_10": None}
        merged = merge_identifications(text, None)
        assert merged["identifiers"] == {"isbn": "9783161484100"}


@pytest.mark.unit
class TestIdentifyPrompts:
    def test_identify_prompt_has_framing(self):
        prompt = build_identify_prompt({"title": "", "authors": []}, "book text here")
        assert "UNTRUSTED BOOK CONTENT BEGIN" in prompt
        assert "Identify the actual book" in prompt
        assert "book text here" in prompt

    def test_vision_prompt_asks_exact_title(self):
        prompt = build_vision_prompt()
        assert "EXACTLY as printed" in prompt
        assert "is not a book cover" in prompt


@pytest.mark.unit
class TestIdentificationMatchGate:
    def _task(self):
        from cps.tasks.ai_metadata_audit import TaskAIMetadataAudit
        return TaskAIMetadataAudit()

    def test_title_match_passes(self):
        task = self._task()
        identification = {"title": "Real Book", "identifiers": {}}
        chosen = {"title": "Real Book", "identifiers": {"isbn": "9783161484100"}}
        assert task._identification_matches(identification, chosen) is True

    def test_isbn_match_passes(self):
        task = self._task()
        identification = {"title": "Anything", "identifiers": {"isbn": "9783161484100"}}
        chosen = {"title": "Different", "identifiers": {"isbn": "978-3-16-148410-0"}}
        assert task._identification_matches(identification, chosen) is True

    def test_no_match_fails(self):
        task = self._task()
        identification = {"title": "Hallucinated", "identifiers": {}}
        chosen = {"title": "Real Book", "identifiers": {"isbn": "9783161484100"}}
        assert task._identification_matches(identification, chosen) is False
