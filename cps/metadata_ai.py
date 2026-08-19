# -*- coding: utf-8 -*-
"""Privacy-conscious book excerpt extraction and OpenRouter metadata inference."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import time
import warnings
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence
from urllib.parse import unquote, urljoin
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from pypdf import PdfReader


MAX_BOOK_BYTES = 96 * 1024 * 1024
MAX_ARCHIVE_TEXT_BYTES = 24 * 1024 * 1024
MAX_FIRST_CHARS = 8000
MAX_LAST_CHARS = 4000


class MetadataAIUnavailable(RuntimeError):
    pass


class OpenRouterCallError(MetadataAIUnavailable):
    """OpenRouter call failure carrying per-status outcome for run statistics."""

    def __init__(self, message, status_code=None, retry_after=None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True)
class BookExcerpt:
    format: str
    first: str
    last: str
    digest: str

    @property
    def text(self) -> str:
        return "FIRST PAGES:\n{}\n\nLAST PAGES:\n{}".format(self.first, self.last)


def _guess_image_mime(data: bytes) -> str:
    """Sniff common image formats from magic bytes."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _validated_isbn(value: Any, length: int) -> Optional[str]:
    cleaned = re.sub(r"[^0-9Xx]", "", str(value or "")).upper()
    if len(cleaned) != length:
        return None
    if length == 13 and cleaned.isdigit():
        total = sum((1 if index % 2 == 0 else 3) * int(char) for index, char in enumerate(cleaned[:12]))
        return cleaned if (10 - (total % 10)) % 10 == int(cleaned[-1]) else None
    if length == 10 and cleaned[:9].isdigit() and (cleaned[-1].isdigit() or cleaned[-1] == "X"):
        total = sum((10 - index) * (10 if char == "X" else int(char)) for index, char in enumerate(cleaned))
        return cleaned if total % 11 == 0 else None
    return None


def _html_text(raw: bytes) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(raw, "lxml")
    for element in soup(["script", "style", "svg", "nav"]):
        element.decompose()
    return _clean_text(soup.get_text(" "))


def _safe_zip_name(name: str) -> Optional[str]:
    normalized = posixpath.normpath(unquote(name).replace("\\", "/")).lstrip("/")
    if not normalized or normalized == ".." or normalized.startswith("../"):
        return None
    return normalized


def _epub_spine_names(archive: zipfile.ZipFile) -> List[str]:
    names = set(archive.namelist())
    try:
        container = ElementTree.fromstring(archive.read("META-INF/container.xml"))
        rootfile = next(
            element.attrib.get("full-path")
            for element in container.iter()
            if element.tag.rsplit("}", 1)[-1] == "rootfile" and element.attrib.get("full-path")
        )
        rootfile = _safe_zip_name(rootfile or "")
        if not rootfile or rootfile not in names:
            return []
        package = ElementTree.fromstring(archive.read(rootfile))
        manifest = {
            element.attrib.get("id"): element.attrib.get("href")
            for element in package.iter()
            if element.tag.rsplit("}", 1)[-1] == "item"
        }
        base = posixpath.dirname(rootfile) + "/"
        ordered = []
        for element in package.iter():
            if element.tag.rsplit("}", 1)[-1] != "itemref":
                continue
            href = manifest.get(element.attrib.get("idref"))
            name = _safe_zip_name(urljoin(base, href or ""))
            if name and name in names:
                ordered.append(name)
        return ordered
    except (KeyError, StopIteration, ElementTree.ParseError, zipfile.BadZipFile):
        return []


def _bounded_sections(texts: Iterable[str], limit: int) -> str:
    parts: List[str] = []
    remaining = limit
    for text in texts:
        cleaned = _clean_text(text)
        if not cleaned:
            continue
        part = cleaned[:remaining]
        parts.append(part)
        remaining -= len(part)
        if remaining <= 0:
            break
    return "\n\n".join(parts)[:limit]


def _extract_epub(path: Path) -> BookExcerpt:
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        text_infos = [
            info for info in infos
            if info.filename.lower().endswith((".xhtml", ".html", ".htm", ".xml", ".opf", ".ncx"))
        ]
        if sum(info.file_size for info in text_infos) > MAX_ARCHIVE_TEXT_BYTES:
            raise ValueError("EPUB expanded contents exceed the metadata extraction limit")
        ordered = _epub_spine_names(archive)
        if not ordered:
            ordered = sorted(
                info.filename
                for info in infos
                if info.filename.lower().endswith((".xhtml", ".html", ".htm"))
                and _safe_zip_name(info.filename)
            )
        first_count = min(5, max(1, len(ordered) - 1)) if ordered else 0
        first_names = ordered[:first_count]
        remaining_count = len(ordered) - first_count
        last_names = ordered[-min(3, remaining_count):] if remaining_count else []
        first = _bounded_sections((_html_text(archive.read(name)) for name in first_names), MAX_FIRST_CHARS)
        last = _bounded_sections((_html_text(archive.read(name)) for name in last_names), MAX_LAST_CHARS)
    if len(first) + len(last) < 80:
        raise ValueError("EPUB does not contain enough readable text")
    digest = hashlib.sha256((first + "\0" + last).encode("utf-8")).hexdigest()
    return BookExcerpt("epub", first, last, digest)


def _extract_pdf(path: Path) -> BookExcerpt:
    reader = PdfReader(str(path))
    total = len(reader.pages)
    first_indexes = list(range(min(3, total)))
    last_indexes = [index for index in range(max(0, total - 2), total) if index not in first_indexes]

    def page_text(indexes: Iterable[int], limit: int) -> str:
        return _bounded_sections((reader.pages[index].extract_text() or "" for index in indexes), limit)

    first = page_text(first_indexes, MAX_FIRST_CHARS)
    last = page_text(last_indexes, MAX_LAST_CHARS)
    if len(first) + len(last) < 80:
        raise ValueError("PDF does not contain enough extractable text")
    digest = hashlib.sha256((first + "\0" + last).encode("utf-8")).hexdigest()
    return BookExcerpt("pdf", first, last, digest)


def extract_book_excerpt(path: Path) -> BookExcerpt:
    resolved = Path(path).resolve(strict=True)
    if not resolved.is_file() or resolved.stat().st_size > MAX_BOOK_BYTES:
        raise ValueError("Book file is missing or exceeds the metadata extraction limit")
    suffix = resolved.suffix.lower()
    if suffix in (".epub", ".kepub"):
        return _extract_epub(resolved)
    if suffix == ".pdf":
        return _extract_pdf(resolved)
    raise ValueError("AI metadata extraction currently supports EPUB and PDF")


INFERENCE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": ["string", "null"], "maxLength": 500},
        "authors": {"type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 8},
        "isbn_10": {"type": ["string", "null"], "maxLength": 32},
        "isbn_13": {"type": ["string", "null"], "maxLength": 32},
        "publisher": {"type": ["string", "null"], "maxLength": 300},
        "published_year": {"type": ["integer", "null"], "minimum": 1000, "maximum": 2200},
        "language": {"type": ["string", "null"], "maxLength": 12, "description": "ISO 639 language code"},
        "series": {"type": ["string", "null"], "maxLength": 300},
        "series_index": {"type": ["number", "null"]},
        "queries": {"type": "array", "items": {"type": "string", "maxLength": 300}, "minItems": 1, "maxItems": 3},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence": {"type": "string", "maxLength": 500},
    },
    "required": [
        "title", "authors", "isbn_10", "isbn_13", "publisher", "published_year",
        "language", "series", "series_index", "queries", "confidence", "evidence",
    ],
}


class OpenRouterMetadataClient:
    endpoint = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self, post: Any = None, worker_path: Optional[Path] = None):
        self._post = post
        self._worker_path = worker_path or (Path(__file__).resolve().parents[1] / "scripts" / "openrouter_metadata_worker.py")
        self._cache: Dict[str, tuple[float, Dict[str, Any]]] = {}

    def _request_content(self, payload: Dict[str, Any], api_key: str, hard_timeout: float) -> Any:
        if self._post is not None:
            response = self._post(
                self.endpoint,
                headers={
                    "Authorization": "Bearer " + api_key,
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://books.multivac.club/",
                    "X-Title": "Calibre-Web Automated metadata inference",
                },
                json=payload,
                timeout=(3.05, hard_timeout),
            )
            response.raise_for_status()
            return response.json()["choices"][0]["message"]["content"]

        try:
            completed = subprocess.run(
                [sys.executable, str(self._worker_path)],
                input=json.dumps({"payload": payload, "read_timeout_seconds": hard_timeout}),
                text=True,
                capture_output=True,
                timeout=hard_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise OpenRouterCallError("OpenRouter metadata inference exceeded its wall-clock deadline") from None
        if completed.returncode != 0:
            status_code = None
            retry_after = None
            if completed.stdout:
                try:
                    info = json.loads(completed.stdout)
                    status_code = info.get("status")
                    retry_after = info.get("retry_after")
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
            raise OpenRouterCallError(
                "OpenRouter metadata inference worker failed",
                status_code=status_code,
                retry_after=retry_after,
            )
        if not completed.stdout:
            raise MetadataAIUnavailable("OpenRouter metadata inference worker returned no output")
        try:
            return json.loads(completed.stdout)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise MetadataAIUnavailable("OpenRouter metadata inference worker returned invalid output") from None

    def _build_payload(self, prompt: str, schema_name: str, schema: Dict[str, Any],
                       max_tokens: int, model: str,
                       images: Sequence[bytes] = ()) -> Dict[str, Any]:
        """Single payload constructor.

        Every pass inherits the same privacy/routing block: zero-data-retention
        provider routing (also top-level, defense in depth), data-collection
        denied, reasoning disabled, strict JSON Schema output. When images are
        present the user message becomes a content array (text + image_url
        data parts) so vision models receive the same block.
        """
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": "You are a careful multilingual book cataloger. Never fabricate bibliographic facts."},
        ]
        image_parts = []
        for image in list(images or [])[:2]:
            image_parts.append({
                "type": "image_url",
                "image_url": {"url": "data:{};base64,{}".format(_guess_image_mime(image), base64.b64encode(image).decode("ascii"))},
            })
        if image_parts:
            user_content: Any = [{"type": "text", "text": prompt}] + image_parts
        else:
            user_content = prompt
        messages.append({"role": "user", "content": user_content})
        # require_parameters restricts routing to providers supporting every
        # parameter; no provider supports image input + strict structured
        # output + all params, so it is dropped for vision calls (zdr and
        # data_collection deny are preserved).
        return {
            "model": model,
            "messages": messages,
            "reasoning": {"enabled": False, "exclude": True},
            "temperature": 0,
            "max_tokens": int(max_tokens),
            "provider": {
                "require_parameters": not bool(image_parts),
                "data_collection": "deny",
                "zdr": True,
            },
            "zdr": True,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": schema},
            },
        }

    def complete(self, prompt: str, schema: Dict[str, Any], max_tokens: int,
                 timeout: Optional[float] = None, cache_key_extra: Sequence[Any] = (),
                 schema_name: str = "metadata_inference", model: Optional[str] = None,
                 images: Sequence[bytes] = ()) -> Dict[str, Any]:
        """Generic structured-output completion with pass-aware caching.

        cache_key_extra must contain every input that shapes the output
        (excerpt digest prefix, stable metadata fingerprint, provider-records
        fingerprint for selection passes) plus a pass identifier, otherwise
        cached verdicts can be reused across passes or stale inputs. Images
        (book cover bytes, bounded by the caller) are fingerprinted into the
        cache key so vision verdicts are keyed by the exact image.
        """
        api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not api_key:
            raise MetadataAIUnavailable("OpenRouter is not configured")
        model = (model or os.getenv("OPENROUTER_METADATA_MODEL", "deepseek/deepseek-v4-flash-0731")).strip()
        image_digests = [hashlib.sha256(image).hexdigest()[:16] for image in (images or [])]
        key_parts = [str(part) for part in cache_key_extra if part is not None] + [model, schema_name] + image_digests
        cache_key = hashlib.sha256("\0".join(key_parts).encode("utf-8")).hexdigest()
        cached = self._cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return dict(cached[1])

        payload = self._build_payload(prompt, schema_name, schema, max_tokens, model, images=images)
        if timeout is None:
            timeout = float(os.getenv("CWA_METADATA_AI_TIMEOUT_SECONDS", "12"))
        hard_timeout = max(2.0, min(30.0, timeout))
        try:
            content = self._request_content(payload, api_key, hard_timeout)
            result = content if isinstance(content, dict) else json.loads(content)
        except MetadataAIUnavailable:
            raise
        except (requests.RequestException, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise MetadataAIUnavailable("OpenRouter metadata inference failed") from exc
        if not isinstance(result, dict):
            raise MetadataAIUnavailable("OpenRouter returned invalid metadata")
        if len(self._cache) >= 512:
            # Bound the in-memory cache: drop the oldest entry (dicts preserve insertion order).
            self._cache.pop(next(iter(self._cache)), None)
        self._cache[cache_key] = (time.monotonic() + 3600, dict(result))
        return dict(result)

    def infer(self, excerpt: BookExcerpt, current: Mapping[str, Any]) -> Dict[str, Any]:
        current_json = json.dumps(dict(current), ensure_ascii=False, separators=(",", ":"), default=str)
        prompt = (
            "Infer bibliographic metadata from the bounded first/last-page excerpt below. "
            "Use only evidence in the excerpt or current record. Do not infer plot details as metadata. "
            "Use null for unknown scalar fields and [] for unknown authors. Generate up to three concise "
            "catalog search queries, strongest first, normally exact title plus author or ISBN.\n\n"
            "CURRENT RECORD:\n{}\n\n{}"
        ).format(current_json, excerpt.text)
        result = self.complete(
            prompt,
            INFERENCE_SCHEMA,
            max_tokens=900,
            cache_key_extra=("infer", excerpt.digest, current_json),
            schema_name="book_metadata",
        )
        if not result.get("queries"):
            raise MetadataAIUnavailable("OpenRouter returned incomplete metadata")
        cleaned = {key: result.get(key) for key in INFERENCE_SCHEMA["properties"]}
        for key, limit in (("title", 500), ("publisher", 300), ("language", 12), ("series", 300), ("evidence", 500)):
            value = cleaned.get(key)
            cleaned[key] = str(value).strip()[:limit] if value is not None else None
        cleaned["authors"] = [str(author).strip() for author in cleaned.get("authors") or [] if str(author).strip()][:8]
        cleaned["queries"] = [" ".join(str(query).split())[:300] for query in cleaned.get("queries") or [] if query][:3]
        cleaned["isbn_10"] = _validated_isbn(cleaned.get("isbn_10"), 10)
        cleaned["isbn_13"] = _validated_isbn(cleaned.get("isbn_13"), 13)
        cleaned["confidence"] = max(0.0, min(1.0, float(cleaned.get("confidence") or 0.0)))
        return cleaned


openrouter_metadata_client = OpenRouterMetadataClient()
