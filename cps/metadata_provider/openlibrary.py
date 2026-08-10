# -*- coding: utf-8 -*-
"""Open Library metadata provider using the public Search API."""

from typing import Any, Dict, List, Optional

import requests

from cps import constants, logger
from cps.isoLanguages import get_lang3, get_language_name
from cps.services.Metadata import MetaRecord, MetaSourceInfo, Metadata


log = logger.create()

_BIBLIOGRAPHIC_LANGUAGE_CODES = {
    "alb": "sqi", "arm": "hye", "baq": "eus", "bur": "mya", "chi": "zho",
    "cze": "ces", "dut": "nld", "fre": "fra", "geo": "kat", "ger": "deu",
    "gre": "ell", "ice": "isl", "mac": "mkd", "mao": "mri", "may": "msa",
    "per": "fas", "rum": "ron", "slo": "slk", "tib": "bod", "wel": "cym",
}


class OpenLibrary(Metadata):
    __name__ = "Open Library"
    __id__ = "openlibrary"
    DESCRIPTION = "Open Library"
    META_URL = "https://openlibrary.org/"
    SEARCH_URL = "https://openlibrary.org/search.json"

    def search(self, query: str, generic_cover: str = "", locale: str = "en") -> Optional[List[MetaRecord]]:
        if not self.active or not query:
            return []
        try:
            response = requests.get(
                self.SEARCH_URL,
                params={
                    "q": query,
                    "limit": 12,
                    "fields": (
                        "key,title,author_name,first_publish_year,isbn,publisher,language,"
                        "cover_i,subject"
                    ),
                },
                headers={"User-Agent": constants.USER_AGENT},
                timeout=(3.05, 5),
            )
            response.raise_for_status()
            documents = response.json().get("docs", [])
        except (requests.RequestException, ValueError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            log.warning("Open Library metadata search failed (status=%s, error=%s)", status, type(exc).__name__)
            return []
        return [self._parse(document, generic_cover, locale) for document in documents if document.get("title")]

    def _parse(self, document: Dict[str, Any], generic_cover: str, locale: str) -> MetaRecord:
        work_key = str(document.get("key") or "")
        identifiers: Dict[str, str] = {"openlibrary": work_key.rsplit("/", 1)[-1]}
        isbns = [str(value) for value in document.get("isbn") or []]
        isbn13 = next((value for value in isbns if len(value.replace("-", "")) == 13), None)
        isbn10 = next((value for value in isbns if len(value.replace("-", "")) == 10), None)
        if isbn13:
            identifiers["isbn"] = isbn13
        elif isbn10:
            identifiers["isbn"] = isbn10

        languages = []
        for language in (document.get("language") or [])[:3]:
            try:
                language_code = get_lang3(language)
                language_code = _BIBLIOGRAPHIC_LANGUAGE_CODES.get(language_code, language_code)
                name = get_language_name(locale, language_code)
            except Exception:
                name = str(language)
            if name and name not in languages:
                languages.append(name)

        cover_id = document.get("cover_i")
        cover = "https://covers.openlibrary.org/b/id/{}-L.jpg".format(cover_id) if cover_id else generic_cover
        return MetaRecord(
            id=work_key.rsplit("/", 1)[-1],
            title=str(document.get("title") or ""),
            authors=[str(author) for author in document.get("author_name") or []],
            url="https://openlibrary.org" + work_key if work_key.startswith("/") else self.META_URL,
            source=MetaSourceInfo(id=self.__id__, description=self.DESCRIPTION, link=self.META_URL),
            cover=cover,
            identifiers=identifiers,
            publisher=next(iter(document.get("publisher") or []), None),
            publishedDate=str(document.get("first_publish_year") or ""),
            languages=languages,
            tags=[str(tag) for tag in (document.get("subject") or [])[:10]],
        )
