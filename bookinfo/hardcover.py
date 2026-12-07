"""Hardcover, for a search result's book details when neither Goodreads API returns them.

Hardcover records the Goodreads id of each edition it knows (book_mappings, platform 1), so
the edition Goodreads' search returned is found directly, with its own ISBN, format, language,
publisher and cover. Hardcover has no Goodreads work, author or series ids, which Readarr files
books by, so the work, author and series come from the search hit; authors are never looked up
here. Used only with an API key (HARDCOVER_API_KEY, from hardcover.app's account
settings, API).

Hardcover allows 60 requests a minute; this sends one per batch of books.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

API_URL = "https://api.hardcover.app/v1/graphql"
CONTACT = os.getenv("BOOKINFO_CONTACT", "https://github.com/ricetim/readarr-rresurrected")
GOODREADS_PLATFORM = 1

_QUERY = """
query BooksByGoodreadsId($ids: [String!]) {
  book_mappings(where: {platform_id: {_eq: %d}, external_id: {_in: $ids}}, limit: 100) {
    external_id
    book { id title subtitle description release_year release_date rating ratings_count image { url } }
    edition {
      id title subtitle isbn_13 asin pages release_date edition_format
      language { language }
      image { url }
      publisher { name }
    }
  }
}
""" % GOODREADS_PLATFORM


class HardcoverClient:
    def __init__(self, api_key: str, rate: float = 1.0):
        api_key = api_key.strip()
        if api_key.lower().startswith("bearer "):
            api_key = api_key[7:].strip()
        self._interval = 1.0 / rate
        self._last = 0.0
        self._lock = asyncio.Lock()
        self._disabled = False
        self._client = httpx.AsyncClient(
            timeout=30.0,
            headers={
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
                "user-agent": f"readarr-rresurrected bookinfo ({CONTACT})",
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _mappings(self, ids: list[int]) -> list[dict]:
        async with self._lock:
            wait = self._last + self._interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
        response = await self._client.post(API_URL, json={"query": _QUERY, "variables": {"ids": [str(i) for i in ids]}})
        if response.status_code in (401, 403):
            # A bad key stays bad; asking again would only repeat the error
            self._disabled = True
            logger.warning("Hardcover rejected the API key (HTTP %d); not using Hardcover until restarted", response.status_code)
            return []
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            raise ValueError(f"Hardcover GraphQL errors: {payload['errors']}")
        return (payload.get("data") or {}).get("book_mappings") or []

    async def book_nodes(self, edition_ids: list[int], hints: dict[int, dict]) -> dict[int, dict]:
        """GraphQL-shaped book nodes by Goodreads edition id, for editions with a search hint."""
        wanted = [i for i in edition_ids if i in hints]
        if not wanted or self._disabled:
            return {}
        try:
            mappings = await self._mappings(wanted)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Hardcover lookup failed for %d books: %s", len(wanted), exc)
            return {}

        nodes: dict[int, dict] = {}
        for mapping in mappings:
            try:
                edition_id = int(mapping.get("external_id") or 0)
            except ValueError:
                continue
            # Only the books asked for: an answer can carry others the caller already has
            if edition_id in wanted and edition_id not in nodes and mapping.get("book"):
                nodes[edition_id] = _node(edition_id, hints[edition_id], mapping["book"], mapping.get("edition") or {})
        missing = len(wanted) - len(nodes)
        if missing:
            logger.info("Hardcover has no match for %d of %d books", missing, len(wanted))
        return nodes


def _node(edition_id: int, hint: dict, book: dict, edition: dict) -> dict:
    title = hint["title"] or book.get("title") or ""
    released = edition.get("release_date") or book.get("release_date")
    work_released = book.get("release_date") or (f"{book['release_year']:04d}-01-01" if book.get("release_year") else released)
    rating = float(book.get("rating") or 0)
    ratings = int(book.get("ratings_count") or 0)
    image = (edition.get("image") or {}).get("url") or (book.get("image") or {}).get("url") or ""

    return {
        "legacyId": edition_id,
        "id": "",
        "title": title,
        "titlePrimary": edition.get("title") or book.get("title") or title,
        "webUrl": f"https://www.goodreads.com/book/show/{edition_id}",
        "imageUrl": image,
        "description": book.get("description") or "",
        "details": {
            "asin": edition.get("asin") or "",
            "isbn13": edition.get("isbn_13") or "",
            "format": edition.get("edition_format") or "",
            "numPages": edition.get("pages") or None,
            "language": {"name": (edition.get("language") or {}).get("language") or ""},
            "publisher": (edition.get("publisher") or {}).get("name") or "",
            "publicationTime": released,
        },
        "stats": {"averageRating": rating, "ratingsCount": ratings, "ratingsSum": round(rating * ratings)},
        "primaryContributorEdge": {"node": {"legacyId": hint["author_id"], "name": hint["author_name"]}},
        "bookGenres": [],
        # Hardcover's series ids aren't Goodreads', which Readarr files series by; the search's are
        "bookSeries": hint.get("series") or [],
        "work": {
            "legacyId": hint["work_id"],
            "id": "",
            "details": {"webUrl": f"https://www.goodreads.com/work/{hint['work_id']}", "publicationTime": work_released},
            "bestBook": {
                "legacyId": edition_id,
                "title": title,
                "titlePrimary": title,
                "primaryContributorEdge": {"node": {"legacyId": hint["author_id"]}},
            },
            "editions": {"edges": []},
        },
    }
