"""Open Library, the last resort for a search result's book details.

Used when neither of Goodreads' APIs returns a book, and only for books that came from a
Goodreads search: Readarr files books by Goodreads work, edition and author ids, which Open
Library doesn't have, so those and the series come from the search hit, and Open Library
confirms the book and adds what it knows of the work. Never used for authors: rebuilding a bibliography from it
would not match the Goodreads ids a library already has.

Open Library asks API clients to identify themselves and to keep to about 3 requests a second,
and not to harvest in bulk; https://openlibrary.org/developers/api.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

SEARCH_URL = "https://openlibrary.org/search.json"
FIELDS = "key,title,subtitle,author_name,first_publish_year,cover_i,number_of_pages_median"
CONTACT = os.getenv("BOOKINFO_CONTACT", "https://github.com/ricetim/readarr-rresurrected")


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _short(title: str) -> str:
    """The title before any subtitle, for comparing Goodreads' and Open Library's."""
    return _normalize(re.split(r"[:(]", title or "", maxsplit=1)[0])


class OpenLibraryClient:
    def __init__(self, rate: float = 1.0):
        self._interval = 1.0 / rate
        self._last = 0.0
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            timeout=20.0,
            headers={"User-Agent": f"readarr-rresurrected bookinfo ({CONTACT})"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _search(self, params: dict) -> list[dict]:
        async with self._lock:
            wait = self._last + self._interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
        response = await self._client.get(SEARCH_URL, params={**params, "fields": FIELDS})
        response.raise_for_status()
        return response.json().get("docs") or []

    async def _find_work(self, edition_id: int, hint: dict) -> Optional[dict]:
        """The Open Library work for a Goodreads edition: by its id, else by title and author."""
        wanted_title = _short(hint["title"])
        wanted_author = _normalize(hint["author_name"])

        def by_author(doc: dict) -> bool:
            return any(_normalize(a) == wanted_author for a in doc.get("author_name") or [])

        # Open Library's Goodreads ids are entered by people and can be wrong; the author must agree
        docs = await self._search({"q": f"id_goodreads:{edition_id}", "limit": 1})
        if docs and by_author(docs[0]):
            return docs[0]

        docs = await self._search({"title": wanted_title, "author": hint["author_name"], "limit": 5})
        for doc in docs:
            if _short(doc.get("title", "")) == wanted_title and by_author(doc):
                return doc
        return None

    async def book_node(self, edition_id: int, hint: dict) -> Optional[dict]:
        """A GraphQL-shaped book node for a Goodreads edition, from a search hint and Open Library.

        hint holds the Goodreads search hit: work_id, author_id, author_name, title and series.
        """
        try:
            doc = await self._find_work(edition_id, hint)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Open Library lookup failed for edition %s: %s", edition_id, exc)
            return None
        if not doc:
            logger.info("Open Library has no match for edition %s (%s)", edition_id, hint["title"])
            return None

        year = doc.get("first_publish_year")
        released = f"{year:04d}-01-01" if isinstance(year, int) else None
        cover = doc.get("cover_i")
        author = {"legacyId": hint["author_id"], "name": hint["author_name"]}
        title = hint["title"] or doc.get("title", "")

        return {
            "legacyId": edition_id,
            "id": "",
            "title": title,
            "titlePrimary": re.split(r":", title, maxsplit=1)[0].strip(),
            "webUrl": f"https://openlibrary.org{doc.get('key', '')}",
            "imageUrl": f"https://covers.openlibrary.org/b/id/{cover}-L.jpg" if cover else "",
            "description": "",
            # Open Library pools the ISBNs, languages and publishers of all editions; none is
            # known to be this edition's, and a wrong ISBN would mislead import matching
            "details": {
                "asin": "",
                "isbn13": "",
                "format": "",
                "numPages": doc.get("number_of_pages_median"),
                "language": {"name": ""},
                "publisher": "",
                "publicationTime": released,
            },
            "stats": {"averageRating": 0.0, "ratingsCount": 0, "ratingsSum": 0},
            "primaryContributorEdge": {"node": author},
            "bookGenres": [],
            "bookSeries": hint.get("series") or [],
            "work": {
                "legacyId": hint["work_id"],
                "id": "",
                "details": {"webUrl": f"https://www.goodreads.com/work/{hint['work_id']}", "publicationTime": released},
                "bestBook": {
                    "legacyId": edition_id,
                    "title": title,
                    "titlePrimary": title,
                    "primaryContributorEdge": {"node": {"legacyId": hint["author_id"]}},
                },
                "editions": {"edges": []},
            },
        }
