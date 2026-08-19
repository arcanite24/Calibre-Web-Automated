# -*- coding: utf-8 -*-
"""Embedded book cover extraction for AI identification and enrichment.

Extracts the cover image bytes from EPUB/KEPUB (OPF cover-image manifest
entry, meta-cover indirection, or properties='cover-image') and from PDF
(first page rendered via PyMuPDF when available). Bytes are bounded and
downscaled; the caller decides whether they are sent to a vision model.
Design contract: AI_METADATA_AUDIT_PLAN.md §18.4.
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree

try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - environment dependent
    _PIL_AVAILABLE = False

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 exposes pymupdf directly
    _FITZ_AVAILABLE = True
except ImportError:  # pragma: no cover - environment dependent
    try:
        import fitz  # older alias
        _FITZ_AVAILABLE = True
    except ImportError:  # pragma: no cover - environment dependent
        _FITZ_AVAILABLE = False


MAX_COVER_BYTES = 5 * 1024 * 1024
MAX_IMAGE_DIMENSION = 1024
PDF_RENDER_DPI = 96
OPF_NS = "http://www.idpf.org/2007/opf"
CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"


def _is_image(data: bytes) -> bool:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:4] == b"GIF8":
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    if data[:6] in (b"\x00\x00\x00\x0cjtB2", b"\x00\x00\x00\x0ejP  "):
        return True  # JPEG2000 (jP2 / jpg2)
    return False


def _downscale(data: bytes) -> bytes:
    """Resize to ≤1024px long edge as JPEG; falls back to raw bytes."""
    if not _PIL_AVAILABLE or len(data) > MAX_COVER_BYTES:
        return data
    try:
        image = Image.open(io.BytesIO(data))
        image.thumbnail((MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION))
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=85)
        return output.getvalue()
    except Exception:
        return data


def _epub_opf_path(archive: zipfile.ZipFile) -> Optional[str]:
    try:
        container = archive.read("META-INF/container.xml")
    except (KeyError, zipfile.BadZipFile):
        return None
    try:
        root = ElementTree.fromstring(container)
    except ElementTree.ParseError:
        return None
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == "rootfile" and element.get("full-path"):
            return element.get("full-path")
    return None


def _epub_cover_href(tree, opf_dir: str) -> Optional[str]:
    """Resolve the cover image href from the OPF manifest (manual walk,
    lxml-independent)."""
    manifest = None
    for element in tree.iter():
        if element.tag.rsplit("}", 1)[-1] == "manifest":
            manifest = element
            break
    if manifest is None:
        return None
    cover_id = None
    for element in tree.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "meta" and element.get("name") == "cover":
            cover_id = element.get("content")
            break
    for item in manifest:
        item_id = item.get("id") or ""
        properties = item.get("properties") or ""
        if item_id == "cover-image" or properties == "cover-image" or (cover_id and item_id == cover_id):
            href = item.get("href")
            if href and href.rsplit(".", 1)[-1].lower() not in ("xhtml", "html", "htm", "xml"):
                return posixpath.normpath(posixpath.join(opf_dir, href))
    return None


def _epub_cover_bytes(path: Path) -> Optional[bytes]:
    try:
        with zipfile.ZipFile(path) as archive:
            opf_path = _epub_opf_path(archive)
            if not opf_path:
                return None
            try:
                opf = archive.read(opf_path)
            except KeyError:
                return None
            try:
                tree = ElementTree.fromstring(opf)
            except ElementTree.ParseError:
                return None
            href = _epub_cover_href(tree, posixpath.dirname(opf_path))
            if not href:
                return None
            try:
                data = archive.read(href)
            except KeyError:
                return None
            if len(data) > MAX_COVER_BYTES or not _is_image(data):
                return None
            return _downscale(data)
    except (zipfile.BadZipFile, OSError, ValueError):
        return None


def _pdf_first_page_bytes(path: Path) -> Optional[bytes]:
    if not _FITZ_AVAILABLE:
        return None
    try:
        document = fitz.open(str(path))
        try:
            if document.needs_pass or document.page_count == 0:
                return None
            page = document[0]
            matrix = fitz.Matrix(PDF_RENDER_DPI / 72.0, PDF_RENDER_DPI / 72.0)
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            data = pixmap.tobytes("png")
        finally:
            document.close()
        if len(data) > MAX_COVER_BYTES:
            return None
        return _downscale(data)
    except Exception:
        return None


def extract_embedded_cover(path: Path) -> Optional[bytes]:
    """Return bounded cover image bytes for a book file, or None."""
    suffix = str(path).lower().rsplit(".", 1)[-1] if "." in str(path) else ""
    if suffix in ("epub", "kepub"):
        return _epub_cover_bytes(path)
    if suffix == "pdf":
        return _pdf_first_page_bytes(path)
    return None
