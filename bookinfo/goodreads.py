from __future__ import annotations

import asyncio
import binascii
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable, Coroutine, Optional

import httpx

import google_books
from goodreads_xml import node_from_book_show, parse_author_list, parse_search, parse_series_list
from hardcover import HardcoverClient
from open_library import OpenLibraryClient

from models import classify_edition, dedup_editions

logger = logging.getLogger(__name__)

GRAPHQL_URL = binascii.unhexlify(
    "68747470733a2f2f6b7862776d716f76366a676733646161616d62373434796375342e61707073796e"
    "632d6170692e75732d656173742d312e616d617a6f6e6177732e636f6d2f6772617068716c"
).decode()
# Rotated 2026-09-05: Goodreads revoked the previous key on 2026-08-29, which made every
# GraphQL call return 401 and took out search and author refresh entirely.
# See https://github.com/blampe/rreading-glasses/issues/586.
GRAPHQL_KEY = binascii.unhexlify(
    "6461322d643266797579627773626633706f797175766270326d62697775"
).decode()
# Goodreads ships this same key in the HTML of its own public book pages, so when they
# rotate it we can rediscover it rather than wait for a human to notice. Rotation on
# 2026-08-29 broke every self-hosted instance for days; see rreading-glasses issue #586.
# Several candidates: Goodreads intermittently answers 202 with an empty body as bot
# mitigation, and any single book page could one day stop embedding the key.
KEY_DISCOVERY_URLS = (
    "https://www.goodreads.com/book/show/2767052-the-hunger-games",
    "https://www.goodreads.com/book/show/3.Harry_Potter_and_the_Sorcerer_s_Stone",
    "https://www.goodreads.com/book/show/5907.The_Hobbit",
)
KEY_PATTERN = re.compile(r"da2-[a-z0-9]{26}")
KEY_REFRESH_MIN_INTERVAL = 300.0  # seconds; stops a burst of 401s causing a scrape storm
DISCOVERY_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

XML_BASE = "https://www.goodreads.com"
XML_KEY = binascii.unhexlify(
    "543772537858796441735a6730645533504a7a466877"
).decode()
# The XML API takes seconds a book; a search asks it for at most this many authors' portraits
PORTRAIT_LOOKUPS = 3

# ---------------------------------------------------------------------------
# GraphQL query strings (replicated exactly from rreading-glasses)
# ---------------------------------------------------------------------------

_BOOK_FRAGMENT = """
fragment BookInfo on Book {
  id legacyId description(stripped: true)
  bookGenres { genre { name } }
  bookSeries { series { id title webUrl } seriesPlacement }
  details {
    asin isbn13 format numPages
    language { name }
    officialUrl publisher publicationTime
  }
  imageUrl
  primaryContributorEdge { node { id name legacyId webUrl profileImageUrl description } }
  stats { averageRating ratingsCount ratingsSum }
  title titlePrimary webUrl
}
"""

_GET_BOOK_QUERY = (
    _BOOK_FRAGMENT
    + """
query GetBook($legacyId: Int!) {
  getBookByLegacyId(legacyId: $legacyId) {
    ...BookInfo
    work {
      id legacyId
      details { webUrl publicationTime }
      bestBook {
        legacyId title titlePrimary
        primaryContributorEdge { role node { legacyId } }
      }
      editions { edges { node { ...BookInfo } } }
    }
  }
}
"""
)

_GET_AUTHOR_WORKS_QUERY = """
query GetAuthorWorks(
  $getWorksByContributorInput: GetWorksByContributorInput!
  $pagination: PaginationInput!
) {
  getWorksByContributor(
    getWorksByContributorInput: $getWorksByContributorInput
    pagination: $pagination
  ) {
    edges {
      node {
        id
        bestBook {
          legacyId
          primaryContributorEdge { role node { legacyId } }
          secondaryContributorEdges { role }
        }
      }
    }
    pageInfo { hasNextPage nextPageToken }
  }
}
"""

_GET_EDITIONS_QUERY = """
query GetEditions($workId: ID!, $pagination: PaginationInput!) {
  getEditions(id: $workId, pagination: $pagination) {
    edges { node { id legacyId } }
    pageInfo { hasNextPage nextPageToken }
  }
}
"""

# The edge interface exposes no "node"; it must be reached through the concrete edge
# type. Goodreads versioned that type to SearchBookEdgeV2, which broke the previous
# "edges { node { ... } }" form with:
#   Field 'node' in type 'SearchResultsEdge' is undefined
_SEARCH_BY_AUTHOR_QUERY = """
query SearchByAuthor($query: String!) {
  searchResults(input: {query: $query, type: BOOK, field: AUTHOR}, pagination: {limit: 20}) {
    totalCount
    edges {
      ... on SearchBookEdgeV2 {
        node {
          legacyId
          work { legacyId }
          primaryContributorEdge { node { legacyId name } }
        }
      }
    }
  }
}
"""

_SEARCH_QUERY = """
query Search($query: String!) {
  getSearchSuggestions(query: $query) {
    totalCount
    edges {
      ... on SearchBookEdge {
        node {
          work { legacyId bestBook { primaryContributorEdge { node { name legacyId profileImageUrl } } } }
          title legacyId
          bookSeries { series { title webUrl } seriesPlacement }
        }
      }
    }
  }
}
"""

# Inline alias template used in batch_graphql
_BATCH_BOOK_ALIAS = (
    "{alias}: getBookByLegacyId(legacyId: {lid}) {{ ...BookInfo "
    "work {{ id legacyId details {{ webUrl publicationTime }} "
    "bestBook {{ legacyId title titlePrimary "
    "primaryContributorEdge {{ role node {{ legacyId }} }} }} "
    "editions {{ edges {{ node {{ ...BookInfo }} }} }} }} }}"
)


# ---------------------------------------------------------------------------
# Module-level mapping helpers
# ---------------------------------------------------------------------------

def _parse_date(publication_time) -> tuple[Optional[str], Optional[str]]:
    """Parse Goodreads publication time into (ReleaseDate, ReleaseDateRaw).

    Returns (None, None) when no date is available — Readarr's BookResource
    and WorkResource both declare ReleaseDate as DateTime? so null is correct.

    Goodreads may return an ISO string ("2014-04-01T...") or a Unix timestamp
    (integer milliseconds or seconds as a float/int).
    """
    import datetime

    if not publication_time:
        return None, None

    raw: Optional[str] = None

    if isinstance(publication_time, (int, float)):
        try:
            # Unix timestamp; Goodreads uses milliseconds (abs value > 1e10)
            ts = publication_time / 1000.0 if abs(publication_time) > 1e10 else float(publication_time)

            # Python 3.12+ tz-aware UTC timestamp conversion
            dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)

            # Guard against out-of-range or corrupted years (e.g., 20221)
            if 1 <= dt.year <= 2100:
                raw = dt.strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            return None, None
    else:
        # String input parsing
        s_val = str(publication_time).strip()
        if len(s_val) >= 10 and s_val[:4].isdigit():
            # A date Readarr can't parse reads as year 1 there, so only a valid one is passed on
            try:
                parsed = datetime.date.fromisoformat(s_val[:10])
            except ValueError:
                parsed = None
            if parsed and 1 <= parsed.year <= 2100:
                raw = s_val[:10]

    if not raw:
        return None, None

    return f"{raw}T07:00:00Z", raw


def _titles(gql_book: dict) -> dict:
    """Title fields for a Goodreads book node.

    Goodreads' ``title`` is the full title and ``titlePrimary`` only the part
    before the colon. Readarr reads ``Title`` alone, so it must be the full one:
    books in a series often differ only by subtitle ("Magnolia Parks: The Long
    Way Home", "Magnolia Parks: Into the Dark"), and short titles gave them
    identical names, folders and file paths. Readarr derives the short form
    itself wherever it wants one: the {Book TitleNoSub} naming token, indexer
    queries and import matching all strip the subtitle.
    """
    primary = gql_book.get("titlePrimary") or ""
    full = gql_book.get("title") or primary
    return {"Title": full, "FullTitle": full, "ShortTitle": primary or full}


def map_book(gql_book: dict, author_foreign_id: int) -> dict:
    """Map a Goodreads GraphQL book node to a BookResource-shaped dict.

    Sets IsEbook from classify_edition() (Bug 2 fix).
    Guarantees Contributors is non-empty (prevents Readarr deletion).
    """
    details = gql_book.get("details") or {}
    lang_obj = details.get("language") or {}
    fmt = details.get("format", "")
    is_ebook, _ = classify_edition(fmt)

    contrib_edge = gql_book.get("primaryContributorEdge") or {}
    contrib_node = contrib_edge.get("node") or {}
    contrib_id = contrib_node.get("legacyId") or author_foreign_id

    release_date, release_date_raw = _parse_date(details.get("publicationTime"))
    stats = gql_book.get("stats") or {}

    return {
        "ForeignId": gql_book.get("legacyId", 0),
        "KCA": gql_book.get("id", ""),
        "Asin": details.get("asin") or "",
        "Isbn13": details.get("isbn13") or "",
        **_titles(gql_book),
        "Language": lang_obj.get("name", ""),
        "Format": fmt,
        "IsEbook": is_ebook,
        "Publisher": details.get("publisher") or "",
        "NumPages": details.get("numPages"),
        "RatingCount": stats.get("ratingsCount", 0),
        "RatingSum": stats.get("ratingsSum", 0),
        "AverageRating": stats.get("averageRating", 0.0),
        "ImageUrl": gql_book.get("imageUrl") or "",
        "Url": gql_book.get("webUrl") or "",
        "ReleaseDate": release_date,
        "ReleaseDateRaw": release_date_raw,
        "EditionInformation": "",
        "Description": gql_book.get("description") or "",
        "Contributors": [{
            "ForeignId": contrib_id,
            "Role": "Author",
            "Name": contrib_node.get("name") or "",
            "ImageUrl": _author_picture(contrib_node.get("profileImageUrl")),
        }],
    }


def _build_series(works_by_id: dict) -> list:
    """Aggregate per-work series links into the top-level Series list."""
    series_by_id: dict[int, dict] = {}
    for work in works_by_id.values():
        work_id = work.get("ForeignId", 0)
        for s in work.get("Series", []):
            sid = s.get("ForeignId", 0)
            if not sid:
                continue
            if sid not in series_by_id:
                series_by_id[sid] = {
                    "ForeignId": sid,
                    "Title": s.get("Title", ""),
                    "Description": "",
                    "LinkItems": [],
                }
            existing_work_ids = {li["ForeignWorkId"] for li in series_by_id[sid]["LinkItems"]}
            if work_id not in existing_work_ids:
                series_by_id[sid]["LinkItems"].append({
                    "ForeignWorkId": work_id,
                    "PositionInSeries": s.get("PositionInSeries", ""),
                    "SeriesPosition": len(series_by_id[sid]["LinkItems"]) + 1,
                    "Primary": True,
                })
    return list(series_by_id.values())


def map_work(gql_book: dict, editions: list[dict], author_foreign_id: int) -> dict:
    """Map a GetBook response (which wraps a work) to a WorkResource-shaped dict.

    Deduplicates editions via dedup_editions() (Bug 1 fix).
    """
    work = gql_book.get("work") or {}
    best_book = work.get("bestBook") or {}
    work_details = work.get("details") or {}

    genres = [
        g["genre"]["name"]
        for g in (gql_book.get("bookGenres") or [])
        if g and g.get("genre")
    ]

    series_links = []
    for s in gql_book.get("bookSeries") or []:
        if not s:
            continue
        sr = s.get("series") or {}
        web_url = sr.get("webUrl", "")
        m = re.search(r"/series/(\d+)", web_url)
        series_foreign_id = int(m.group(1)) if m else 0
        series_links.append(
            {
                "ForeignId": series_foreign_id,
                "Title": sr.get("title", ""),
                "Url": web_url,
                "PositionInSeries": s.get("seriesPlacement", ""),
            }
        )

    release_date, release_date_raw = _parse_date(work_details.get("publicationTime"))

    books = dedup_editions(editions)

    return {
        "ForeignId": work.get("legacyId", 0),
        "KCA": work.get("id", ""),
        # The work is named after its best book, not the edition that was looked up,
        # which may be a translation.
        **_titles(best_book if best_book.get("title") or best_book.get("titlePrimary") else gql_book),
        "Url": work_details.get("webUrl") or "",
        "ReleaseDate": release_date,
        "ReleaseDateRaw": release_date_raw,
        "Genres": genres,
        "Series": series_links,
        "RelatedWorks": [],
        "Authors": _work_authors(author_foreign_id, editions, books),
        "Books": books,
        # Goodreads' XML API, Hardcover and Open Library give a book without its work's other
        # editions; Readarr mustn't read the editions left out as deleted (issue #20)
        "EditionsIncomplete": not (work.get("editions") or {}).get("edges"),
    }


def _name_from_works(works, author_id: int) -> str:
    """The author's name as their books' editions credit it, or "" if none does."""
    for work in works:
        for book in work.get("Books") or []:
            for contributor in book.get("Contributors") or []:
                if contributor.get("ForeignId") == author_id and contributor.get("Name"):
                    return contributor["Name"]
    return ""


def _work_authors(author_foreign_id: int, editions: list[dict], books: list[dict]) -> list[dict]:
    """The work's authors: the one it was fetched for, then every author its editions credit.

    Readarr files a work under the primary author of its most-rated edition, which for a
    co-authored book need not be the author it was fetched for, and fails to map a work
    whose author isn't listed.
    """
    names = {
        c["ForeignId"]: c.get("Name") or ""
        for e in editions
        for c in e.get("Contributors") or []
        if c.get("Name")
    }
    # The picture shows in search results for an author not yet in the library
    pictures = {
        c["ForeignId"]: c["ImageUrl"]
        for e in editions
        for c in e.get("Contributors") or []
        if c.get("ImageUrl")
    }
    ids = [author_foreign_id] + [c["ForeignId"] for b in books for c in b.get("Contributors") or []]
    return [
        {"ForeignId": i, "Name": names.get(i, ""), "KCA": "", "ImageUrl": pictures.get(i, "")}
        for i in dict.fromkeys(ids)
        if i
    ] or [{"ForeignId": author_foreign_id, "Name": "", "KCA": "", "ImageUrl": ""}]


def _author_picture(url: Optional[str]) -> str:
    """An author's picture, or "" for Goodreads' placeholder for authors without one."""
    url = (url or "").strip()
    return "" if "nophoto" in url else url


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------

class GoodreadsDataError(RuntimeError):
    """Goodreads answered, but not with data that can be used, such as a challenge page."""


class GoodreadsBlockedError(RuntimeError):
    """Goodreads' firewall (AWS WAF) rejected a kind of request.

    Since 2026-12-03 it rejects book and author queries from non-browser clients while
    search queries still pass; before that it rate-limited busy IPs the same way.
    """

    def __init__(self, operation: str, retry_in: float = 0, reason: str = "WAFForbiddenException"):
        super().__init__(f"Goodreads is blocking {operation} requests")
        self.operation = operation
        self.retry_in = retry_in
        self.reason = reason


def _graphql_operation(query: str) -> str:
    """The query's root field, such as getBookByLegacyId: the firewall blocks some, not all."""
    m = re.search(r"\b(get[A-Za-z]+|searchResults)\s*\(", query)
    return m.group(1) if m else "graphql"


def _is_waf_block(response: httpx.Response) -> bool:
    if response.status_code == 403:
        return True
    try:
        errors = response.json().get("errors") or []
    except ValueError:
        return False
    return any(e.get("errorType") == "WAFForbiddenException" for e in errors)


def _is_waf_challenge(response: httpx.Response) -> bool:
    """Goodreads' firewall asking for a browser check: HTTP 202, an empty body, x-amzn-waf-action.

    Only a browser passes one. Since 2026-12-14 Goodreads challenges some page URLs, such as
    /author/list/{id} and /work/editions/{id}, from any client (issue #20).
    """
    if response.headers.get("x-amzn-waf-action"):
        return True
    return response.status_code == 202 and not response.text.strip()


def _xml_endpoint(path: str) -> str:
    """The XML API endpoint a path calls, "xml author/list" for /author/list/2522.xml.

    Goodreads challenges some endpoints and not others, so a challenge blocks only its own.
    """
    return "xml " + "/".join(path.strip("/").split("/")[:2]).removesuffix(".xml")


class RateLimiter:
    """Serialises all requests with a minimum inter-request interval.

    Uses a lock so concurrent coroutines queue up rather than all sleeping
    by the same amount. Rate applies globally across all callers.
    """

    def __init__(self, rate: float):
        self._min_interval = 1.0 / rate
        self._last: float = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._last + self._min_interval - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()


# ---------------------------------------------------------------------------
# Goodreads client
# ---------------------------------------------------------------------------

class GoodreadsClient:
    def __init__(self, rate: float = 3.0, batch_size: int = 20):
        self._rate_limiter = RateLimiter(rate)
        self._batch_size = batch_size
        # After a block, that kind of request fails fast for this long (seconds) instead of
        # sending a whole refresh's worth of requests into the block
        self.block_cooldown = float(os.getenv("BOOKINFO_BLOCK_COOLDOWN", "900"))
        self._blocked_until: dict[str, float] = {}
        self._block_reasons: dict[str, str] = {}
        # Goodreads' XML API answers some requests with a 503 error page; wait before retrying
        self.xml_retry_delay = 2.0
        # Goodreads' XML API terms allowed one request a second; BOOKINFO_GR_RATE is for GraphQL
        self._xml_rate_limiter = RateLimiter(min(rate, float(os.getenv("BOOKINFO_XML_RATE", "1"))))
        # The last resorts for a search result's details, which need the hit's Goodreads ids:
        # Hardcover, with an API key, then Open Library
        api_key = os.getenv("HARDCOVER_API_KEY", "").strip()
        self.hardcover: Optional[HardcoverClient] = HardcoverClient(api_key) if api_key else None
        self.open_library = OpenLibraryClient()
        self._search_hints: dict[int, dict] = {}
        # Authors' portraits by author id, "" for an author known to have none: a book from
        # Hardcover or Open Library has none of its own
        self._portraits: dict[int, str] = {}
        self._client = httpx.AsyncClient(timeout=30.0)
        # Starts from the baked-in value and self-heals if Goodreads rotates it.
        self._api_key = GRAPHQL_KEY
        self._key_lock = asyncio.Lock()
        self._key_refreshed_at = 0.0

    async def close(self) -> None:
        await self._client.aclose()
        await self.open_library.close()
        if self.hardcover:
            await self.hardcover.close()

    def _remember_hit(
        self, edition_id: int, work_id: int, author_id: int, author_name: str, title: str,
        series: Optional[list[dict]] = None,
    ) -> None:
        """Keep a search hit's Goodreads ids and series, which Hardcover and Open Library can't give."""
        if not (edition_id and work_id and author_id):
            return
        self._search_hints[edition_id] = {
            "work_id": work_id, "author_id": author_id, "author_name": author_name, "title": title,
            "series": [s for s in series or [] if s and s.get("series")],
        }
        while len(self._search_hints) > 2000:
            self._search_hints.pop(next(iter(self._search_hints)))

    def _remember_portrait(self, author_id: int, url: Optional[str]) -> None:
        if not author_id:
            return
        self._portraits[author_id] = _author_picture(url)
        while len(self._portraits) > 2000:
            self._portraits.pop(next(iter(self._portraits)))

    def _fill_portraits(self, nodes: list[dict]) -> None:
        """Learn the portraits Goodreads' books carry, and give them to books that have none."""
        for node in nodes:
            author = (node.get("primaryContributorEdge") or {}).get("node") or {}
            # Hardcover's and Open Library's books carry no portrait, not even an empty one
            if "profileImageUrl" in author:
                self._remember_portrait(author.get("legacyId") or 0, author["profileImageUrl"])
        for node in nodes:
            author = (node.get("primaryContributorEdge") or {}).get("node") or {}
            if not author.get("profileImageUrl") and self._portraits.get(author.get("legacyId") or 0):
                author["profileImageUrl"] = self._portraits[author["legacyId"]]

    def _portrait_lookups(self, legacy_ids: list[int], found: dict[int, dict], asking: list[int]) -> list[int]:
        """One book each for the first authors whose portrait isn't known, to ask the XML API for.

        A search's author card shows the portrait its books carry, and none of Hardcover's books
        do. Authors are taken in the search's order; one with a book already being asked for
        needs no other.
        """
        covered = {self._search_hints.get(i, {}).get("author_id") for i in asking}
        lookups: dict[int, int] = {}
        for legacy_id in legacy_ids:
            node = found.get(legacy_id) or {}
            author_id = ((node.get("primaryContributorEdge") or {}).get("node") or {}).get("legacyId") or 0
            if author_id and author_id not in self._portraits and author_id not in covered:
                lookups.setdefault(author_id, legacy_id)
        return list(lookups.values())[:PORTRAIT_LOOKUPS]

    # ------------------------------------------------------------------ #
    # Internal HTTP helpers
    # ------------------------------------------------------------------ #

    async def _refresh_api_key(self, rejected_key: str) -> bool:
        """Rediscover the AppSync key from a public Goodreads page. True if it changed."""
        async with self._key_lock:
            if self._api_key != rejected_key:
                # Another caller already replaced it while we waited on the lock.
                return True

            now = time.monotonic()
            if now - self._key_refreshed_at < KEY_REFRESH_MIN_INTERVAL:
                return False
            self._key_refreshed_at = now

            match = None
            source = ""
            for url in KEY_DISCOVERY_URLS:
                try:
                    response = await self._client.get(
                        url, headers={"User-Agent": DISCOVERY_UA}, follow_redirects=True
                    )
                except Exception as exc:
                    logger.warning("Key discovery request to %s failed: %s", url, exc)
                    continue

                if not response.text:
                    # Goodreads answers 202 with an empty body when it is throttling us.
                    logger.warning(
                        "Key discovery page %s returned HTTP %d with an empty body "
                        "(likely bot mitigation).",
                        url,
                        response.status_code,
                    )
                    continue

                match = KEY_PATTERN.search(response.text)
                if match:
                    source = url
                    break

                logger.warning("No AppSync key present at %s.", url)

            if not match:
                logger.error(
                    "Could not rediscover a Goodreads API key from any of %d candidate pages; "
                    "will retry after %.0fs.",
                    len(KEY_DISCOVERY_URLS),
                    KEY_REFRESH_MIN_INTERVAL,
                )
                return False

            if match.group(0) == rejected_key:
                logger.error(
                    "Goodreads rejected the API key but %s still publishes the same one; "
                    "this may be a block or an auth change rather than a rotation.",
                    source,
                )
                return False

            logger.warning(
                "Goodreads rejected the API key; adopted a newly discovered one from %s.",
                source,
            )
            self._api_key = match.group(0)
            return True

    async def _graphql_raw(
        self, body: dict, allow_key_refresh: bool = True, partial_ok: bool = False
    ) -> dict:
        """Run one GraphQL request and return its data.

        A response whose only errors are RESOURCE_NOT_FOUND raises LookupError, unless
        partial_ok is set: a batch of aliased queries then returns the aliases that
        resolved, with null for the ones that didn't.
        """
        operation = _graphql_operation(body.get("query", ""))
        self.check_not_blocked(operation)

        await self._rate_limiter.acquire()
        used_key = self._api_key
        response = await self._client.post(
            GRAPHQL_URL,
            json=body,
            headers={
                "x-api-key": used_key,
                "content-type": "application/json",
            },
        )

        if _is_waf_block(response):
            self.mark_blocked(operation)

        # Only 401 (UnauthorizedException) means the key was rotated. A 403 is
        # WAFForbiddenException - AWS rate-limiting this IP - which a new key won't fix.
        if response.status_code == 401 and allow_key_refresh:
            if await self._refresh_api_key(used_key):
                return await self._graphql_raw(body, allow_key_refresh=False, partial_ok=partial_ok)

        response.raise_for_status()
        payload = response.json()
        if "errors" in payload:
            if all(e.get("errorType") == "RESOURCE_NOT_FOUND" for e in payload["errors"]):
                if partial_ok:
                    data = dict(payload.get("data") or {})
                    logger.debug("GraphQL: not found: %s", [e.get("path") for e in payload["errors"]])
                    # A book whose work wasn't found is unusable; one with a missing inline
                    # edition or series is fine, as the mappers skip null nodes
                    for e in payload["errors"]:
                        path = e.get("path") or []
                        if len(path) == 2 and path[1] == "work":
                            data[path[0]] = None
                    return data
                raise LookupError("Author not found in Goodreads")
            raise RuntimeError(f"GraphQL errors: {payload['errors']}")
        return payload.get("data", {})

    def check_not_blocked(self, operation: str) -> None:
        retry_in = self._blocked_until.get(operation, 0) - time.monotonic()
        if retry_in > 0:
            raise GoodreadsBlockedError(operation, retry_in, self._block_reasons.get(operation, "WAFForbiddenException"))

    def mark_blocked(self, operation: str, reason: str = "WAFForbiddenException") -> None:
        """Record a block and raise it; requests of this kind fail fast until the cooldown ends."""
        self._blocked_until[operation] = time.monotonic() + self.block_cooldown
        self._block_reasons[operation] = reason
        logger.warning(
            "Goodreads is blocking %s requests (%s); not sending more for %ds",
            operation,
            reason,
            self.block_cooldown,
        )
        raise GoodreadsBlockedError(operation, self.block_cooldown, reason)

    async def graphql_query(self, query: str, variables: dict) -> dict:
        return await self._graphql_raw({"query": query, "variables": variables})

    async def batch_graphql(self, legacy_ids: list[int], for_search: bool = False) -> list[dict]:
        """Fetch books by edition id, as GraphQL book nodes with their work embedded.

        While Goodreads blocks GraphQL book queries the XML API answers instead, one request
        per book and without the work's other editions. It takes seconds a book, so a search's
        results (for_search) are asked of Hardcover first, in one request, and of the XML API
        only for what Hardcover doesn't have and for a few authors' portraits. Other callers'
        books go into the library, so they come from Goodreads first.
        """
        try:
            return await self._batch_graphql(legacy_ids)
        except GoodreadsBlockedError:
            logger.info("Goodreads blocks book queries; fetching %d books from other sources", len(legacy_ids))

        found: dict[int, dict] = {}
        if for_search:
            found.update(await self._from_hardcover(legacy_ids))

        asking = [i for i in legacy_ids if i not in found]
        if for_search:
            asking += self._portrait_lookups(legacy_ids, found, asking)
        failure: Optional[Exception] = None
        try:
            from_xml, failure = await self._xml_books(asking)
            found.update((n["legacyId"], n) for n in from_xml)
        except GoodreadsBlockedError as exc:
            failure = exc

        # The last resorts, for search results neither Goodreads API returned
        if not for_search:
            found.update(await self._from_hardcover([i for i in legacy_ids if i not in found]))
        for legacy_id in legacy_ids:
            hint = self._search_hints.get(legacy_id)
            if legacy_id not in found and hint:
                node = await self.open_library.book_node(legacy_id, hint)
                if node:
                    found[legacy_id] = node

        # Books that came back are kept; with none at all a failure is reported, as Readarr
        # reads an empty answer for a single book as the book having been removed
        if failure and not found:
            raise failure
        self._fill_portraits(list(found.values()))
        order = {lid: i for i, lid in enumerate(legacy_ids)}
        return sorted(found.values(), key=lambda n: order.get(n["legacyId"], len(order)))

    async def _from_hardcover(self, legacy_ids: list[int]) -> dict[int, dict]:
        if not self.hardcover or not legacy_ids:
            return {}
        return await self.hardcover.book_nodes(legacy_ids, self._search_hints)

    async def _batch_graphql(self, legacy_ids: list[int]) -> list[dict]:
        """Fetch multiple books in batched aliased GraphQL requests.

        Sends at most batch_size queries per HTTP request.
        Returns a flat list of book-level dicts (with embedded .work).
        """
        results: list[dict] = []
        for chunk_start in range(0, len(legacy_ids), self._batch_size):
            chunk = legacy_ids[chunk_start : chunk_start + self._batch_size]
            aliases = "\n".join(
                _BATCH_BOOK_ALIAS.format(alias=f"q{i}", lid=lid)
                for i, lid in enumerate(chunk)
            )
            batch_query = _BOOK_FRAGMENT + "{\n" + aliases + "\n}"
            # One edition Goodreads can't find must not lose the rest of the batch
            data = await self._graphql_raw({"query": batch_query}, partial_ok=True)
            missing = []
            for i, lid in enumerate(chunk):
                book_data = data.get(f"q{i}")
                if book_data:
                    results.append(book_data)
                else:
                    missing.append(lid)
            if missing:
                logger.info("Goodreads couldn't find %d of %d books: %s", len(missing), len(chunk), missing)
        return results

    # ------------------------------------------------------------------
    # XML API, used while GraphQL book and author queries are blocked
    # ------------------------------------------------------------------

    async def _xml_get(self, path: str, params: Optional[dict] = None) -> Optional[str]:
        """An XML API response's text, or None for a 404.

        A challenge blocks its endpoint for the cooldown. Never answer one by trying another URL
        for the same data, or by looking like a browser: if Goodreads challenges the API's own
        URLs, the XML API is closed to bookinfo.
        """
        endpoint = _xml_endpoint(path)
        self.check_not_blocked("xml api")
        self.check_not_blocked(endpoint)
        for attempt in range(3):
            await self._xml_rate_limiter.acquire()
            # Again after the wait: a request queued behind one that found a block isn't sent
            self.check_not_blocked("xml api")
            self.check_not_blocked(endpoint)
            response = await self._client.get(f"{XML_BASE}{path}", params={**(params or {}), "key": XML_KEY})
            if response.status_code == 404:
                return None
            if response.status_code == 403:
                self.mark_blocked("xml api")
            if _is_waf_challenge(response):
                self.mark_blocked(endpoint, "a WAF challenge")
            if response.status_code >= 500 and attempt < 2:
                await asyncio.sleep(self.xml_retry_delay * (attempt + 1))
                continue
            response.raise_for_status()
            # Anything but XML, such as an empty 202 (bot mitigation) or a sign-in page, is a
            # failure: read as "no book" or "no series" it would make Readarr delete data
            body = response.text.lstrip()
            if response.status_code != 200 or not (body.startswith("<?xml") or body.startswith("<GoodreadsResponse")):
                raise GoodreadsDataError(f"Goodreads' XML API answered HTTP {response.status_code} without XML for {path}")
            return response.text
        return None

    async def _xml_search(self, query: str) -> list[dict]:
        logger.info("Goodreads blocks search queries; searching its XML API for %r", query)
        text = await self._xml_get("/search/index.xml", {"q": query})
        hits = parse_search(text) if text else []
        for hit in hits:
            self._remember_hit(hit["BookId"], hit["WorkId"], hit["AuthorId"], hit["AuthorName"], hit["Title"])
        return [{"BookId": h["BookId"], "WorkId": h["WorkId"], "Author": {"Id": h["AuthorId"]}} for h in hits]

    async def _xml_books(self, legacy_ids: list[int]) -> tuple[list[dict], Optional[Exception]]:
        """The books the XML API returns, and the first failure for any it didn't.

        Goodreads answers some books with a 503 error page every time; one of them must not fail
        the rest, and Hardcover or Open Library may still have it. A block stops at once.
        The requests overlap: each takes seconds, and the rate limiter spaces only their starts.
        """
        async def book(legacy_id: int) -> Optional[dict]:
            text = await self._xml_get(f"/book/show/{legacy_id}.xml")
            if text is None:
                logger.info("Goodreads' XML API has no book %s", legacy_id)
                return None
            node = node_from_book_show(text)
            if node is None:
                raise GoodreadsDataError(f"Goodreads' XML API answered book {legacy_id} without a book")
            return node

        outcomes = await asyncio.gather(*(book(i) for i in legacy_ids), return_exceptions=True)
        results: list[dict] = []
        failure: Optional[Exception] = None
        for legacy_id, outcome in zip(legacy_ids, outcomes):
            if isinstance(outcome, (httpx.HTTPError, GoodreadsDataError)):
                logger.warning("Goodreads' XML API failed for book %s: %s", legacy_id, outcome)
                failure = failure or outcome
            elif isinstance(outcome, BaseException):
                # A block among them, or a bug
                raise outcome
            elif outcome is not None:
                results.append(outcome)
        return results, failure

    async def _xml_author_page(self, author_id: int, page: int) -> tuple[str, list[dict], int, int]:
        # The API's .xml form: since 2026-12 Goodreads challenges the page form, ?format=xml or not
        text = await self._xml_get(f"/author/list/{author_id}.xml", {"page": page})
        if text is None:
            raise LookupError("Author not found in Goodreads")
        return parse_author_list(text)

    async def _xml_author_series(self, author_id: int) -> tuple[dict[int, list[dict]], bool]:
        """The author's series by work id, and whether the list may be cut short.

        A complete payload without series would read as the author having none, and Readarr
        would drop every series link: a failure here fails the author.
        """
        text = await self._xml_get(f"/series/list/{author_id}.xml")
        if text is None:
            raise GoodreadsDataError(f"Goodreads' XML API has no series list for author {author_id}")
        try:
            return parse_series_list(text)
        except ValueError as exc:
            raise GoodreadsDataError(f"Goodreads' XML API answered author {author_id}'s series list without one") from exc

    async def _xml_works(self, nodes: list[dict], author_id: int, series: dict[int, list[dict]]) -> dict[int, dict]:
        """The author's works among author/list nodes, one per work, its most-rated listing."""
        best = self._xml_primary_works(nodes, author_id, series)
        await self._xml_fill_languages(list(best.values()))
        return {wid: map_work(n, [map_book(n, author_id)], author_id) for wid, n in best.items()}

    async def _xml_fill_languages(self, nodes: list[dict]) -> None:
        """Languages for listed books whose titles suggest a translation.

        author/list gives no language, and Goodreads files some translations as works of their
        own; without one, Readarr's metadata profile can't filter them out. A title with
        non-ASCII letters is usually a translation, and book/show has its language.
        """
        candidates = [n for n in nodes if not n["details"]["language"]["name"] and not n["title"].isascii()]
        for node in candidates[:25]:
            try:
                text = await self._xml_get(f"/book/show/{node['legacyId']}.xml")
            except GoodreadsBlockedError:
                return
            except httpx.HTTPError as exc:
                logger.debug("No language for book %s: %s", node["legacyId"], exc)
                continue
            full = node_from_book_show(text) if text else None
            if full:
                node["details"]["language"] = full["details"]["language"]

    @staticmethod
    def _xml_primary_works(nodes: list[dict], author_id: int, series: dict[int, list[dict]]) -> dict[int, dict]:
        """The author's book nodes among author/list nodes, one per work, its most-rated listing."""
        best: dict[int, dict] = {}
        for node in nodes:
            work_id = node["work"]["legacyId"]
            # author/list includes books the author only illustrated, translated or co-wrote;
            # like the GraphQL path, a work belongs to its primary author
            if not work_id or node["primaryContributorEdge"]["node"]["legacyId"] != author_id:
                continue
            node["bookSeries"] = series.get(work_id, [])
            if work_id not in best or node["stats"]["ratingsCount"] > best[work_id]["stats"]["ratingsCount"]:
                best[work_id] = node
        return best

    async def _xml_author_fast_path(
        self, author_id: int, author_name: str, author_kca: str, author_image_url: str, author_description: str
    ) -> tuple[dict, Optional[str]]:
        logger.info("Goodreads blocks author queries; fetching author %d from its XML API", author_id)
        name, nodes, end, total = await self._xml_author_page(author_id, 1)
        series, series_cut_short = await self._xml_author_series(author_id)
        works_by_id = await self._xml_works(nodes, author_id, series)
        author_dict = {
            "ForeignId": author_id,
            "Kca": author_kca,
            "Name": author_name or name,
            "Description": author_description,
            "ImageUrl": author_image_url,
            "Url": f"https://www.goodreads.com/author/show/{author_id}",
            "Works": list(works_by_id.values()),
            "Series": _build_series(works_by_id),
            "TotalBookCount": total,
            # Readarr deletes no series link the list might have been cut before
            "SeriesIncomplete": series_cut_short,
        }
        return author_dict, ("xml:2" if nodes and end < total else None)

    async def _xml_author_rest(
        self, author_id: int, works_by_id: dict[int, dict], page: int, on_progress: Optional[Callable]
    ) -> bool:
        """Add the author's works from author/list pages from page on, with their series.

        Works already fetched are kept: from GraphQL they have all their editions, and the list
        is sorted by popularity, so an earlier page's listing is the more-rated one. Returns
        whether the series list may be cut short.
        """
        series, series_cut_short = await self._xml_author_series(author_id)
        for _ in range(200):
            _name, nodes, end, total = await self._xml_author_page(author_id, page)
            for work_id, work in (await self._xml_works(nodes, author_id, series)).items():
                works_by_id.setdefault(work_id, work)
            if on_progress:
                on_progress(works_by_id, total)
            if not nodes or end >= total:
                break
            page += 1
        return series_cut_short

    async def _finish_from_xml(
        self,
        author_id: int,
        partial_data: dict,
        works_by_id: dict[int, dict],
        page: int,
        on_progress: Optional[Callable],
        google_supplement_fn: Optional[Callable],
    ) -> dict:
        """Complete the author from author/list pages from page on."""
        series_cut_short = await self._xml_author_rest(author_id, works_by_id, page, on_progress)
        partial_data = {**partial_data, "SeriesIncomplete": bool(partial_data.get("SeriesIncomplete")) or series_cut_short}
        return await self._finish_author(author_id, partial_data, works_by_id, google_supplement_fn)

    async def resolve_author_xml(self, author_id: int) -> tuple[str, str, str, str]:
        """(kca, name, image_url, about) from the author's XML profile; see author_profile."""
        profile = await self.author_profile(author_id)
        return profile["kca"], profile["name"], profile["image_url"], profile["about"]

    async def author_profile(self, author_id: int) -> dict:
        """The author's XML profile: kca, name, image_url, about, born and died.

        The KCA is NOT at <author><uri>; it lives inside each <book>'s <authors>
        list. We scan each book's contributors until we find one whose name
        matches the top-level author name, then return that contributor's URI.
        This mirrors rreading-glasses' legacyAuthorIDtoKCA() logic.

        born and died are ReleaseDate-style dates, or None: a death date tells Readarr
        the author won't publish again.
        """
        empty = {"kca": "", "name": "", "image_url": "", "about": "", "born": None, "died": None}
        text = await self._xml_get(f"/author/show/{author_id}.xml")
        if text is None:
            return empty
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            logger.warning("KCA XML parse error for author %d", author_id)
            return empty
        author_el = root.find(".//author")
        if author_el is None:
            return empty

        name = (author_el.findtext("name") or "").strip()

        # KCA lives inside the books list, not the top-level author element
        kca = ""
        for book_el in author_el.findall("books/book"):
            for contrib_el in book_el.findall("authors/author"):
                if (contrib_el.findtext("name") or "").strip() == name:
                    kca = (contrib_el.findtext("uri") or "").strip()
                    if kca:
                        break
            if kca:
                break

        def date(tag: str) -> Optional[str]:
            return _parse_date((author_el.findtext(tag) or "").strip().replace("/", "-"))[0]

        return {
            "kca": kca,
            "name": name,
            "image_url": (author_el.findtext("image_url") or "").strip(),
            "about": (author_el.findtext("about") or "").strip(),
            "born": date("born_at"),
            "died": date("died_at"),
        }

    async def get_author_works_page(
        self, kca: str, author_id: int, token: Optional[str]
    ) -> tuple[list[dict], Optional[str], int]:
        """Fetch one page of an author's works.

        Filters to works where the target author has role "Author".
        Returns (works, next_page_token). Each work dict has legacyId and workKca.
        """
        pagination: dict[str, Any] = {"limit": 20}
        if token:
            pagination["after"] = token

        data = await self.graphql_query(
            _GET_AUTHOR_WORKS_QUERY,
            {
                "getWorksByContributorInput": {"id": kca},
                "pagination": pagination,
            },
        )
        contributor_data = data.get("getWorksByContributor", {})
        edges = contributor_data.get("edges", [])
        page_info = contributor_data.get("pageInfo", {})
        works: list[dict] = []
        for edge in edges:
            node = edge.get("node", {})
            best_book = node.get("bestBook", {})
            contributor_edge = best_book.get("primaryContributorEdge", {})
            role = contributor_edge.get("role", "")
            contrib_node = contributor_edge.get("node", {})
            if role != "Author" or contrib_node.get("legacyId") != author_id:
                continue
            works.append(
                {"legacyId": best_book.get("legacyId"), "workKca": node.get("id")}
            )

        next_token = (
            page_info.get("nextPageToken") if page_info.get("hasNextPage") else None
        )
        return works, next_token

    async def get_series(self, series_id: int) -> dict:
        """Fetch series data via the Goodreads XML API."""
        text = await self._xml_get(f"/series/show/{series_id}.xml")
        if text is None:
            return {}

        root = ET.fromstring(text)
        series_el = root.find("series")
        if series_el is None:
            return {}

        title = (series_el.findtext("title") or "").strip()
        description = (series_el.findtext("description") or "").strip()
        link_items: list[dict] = []
        for i, sw in enumerate(series_el.findall(".//series_work")):
            work_el = sw.find("work")
            work_id_text = work_el.findtext("id") if work_el is not None else None
            position = (sw.findtext("user_position") or "").strip()
            if not work_id_text:
                continue
            try:
                link_items.append(
                    {
                        "ForeignWorkId": int(work_id_text),
                        "PositionInSeries": position,
                        "SeriesPosition": i + 1,
                        "Primary": False,
                    }
                )
            except ValueError:
                pass

        return {
            "ForeignId": series_id,
            "Title": title,
            "Description": description,
            "LinkItems": link_items,
        }

    async def get_work(self, work_legacy_id: int, edition_id: Optional[int] = None) -> Optional[dict]:
        """Build a WorkResource for a work legacy id, or None if Goodreads has no such work.

        There is no work-by-legacyId query, so the work is built from its best book. The edition
        the caller needs, such as one a user picked, names it: every book Goodreads returns carries
        its work's best book. Without a usable edition, the best book is read from the work's
        public editions page, which Goodreads has challenged since 2026-12 (issue #20). Work and
        book ids share one numeric space, so a book is only used if its work is the one asked for.
        Upstream failures raise, so callers can tell them from a missing work.

        The edition is added when dedup_editions left it out, if it belongs to the work.
        """
        requested: Optional[dict] = None
        edition_failure: Optional[Exception] = None
        # A Google Books edition's id is made up, and as a Goodreads id it names another book
        if edition_id == google_books._synthetic_foreign_id(work_legacy_id):
            edition_id = None
        if edition_id:
            try:
                requested = await self._book_of_work(work_legacy_id, edition_id)
            except (httpx.HTTPError, GoodreadsDataError, GoodreadsBlockedError) as exc:
                logger.warning("work %s: couldn't fetch its edition %s: %s", work_legacy_id, edition_id, exc)
                edition_failure = exc

        if requested:
            gql_book = requested
            best_id = ((requested.get("work") or {}).get("bestBook") or {}).get("legacyId")
            if not best_id:
                try:
                    best_id = await self._best_book_from_editions_page(work_legacy_id)
                except (httpx.HTTPError, GoodreadsDataError, GoodreadsBlockedError) as exc:
                    logger.warning("work %s: couldn't find its best book: %s", work_legacy_id, exc)
            if best_id and best_id != requested.get("legacyId"):
                # The work is named and credited after its best book, as from the editions page;
                # without it, the requested edition, perhaps a translation, serves
                try:
                    gql_book = await self._book_of_work(work_legacy_id, best_id) or requested
                except (httpx.HTTPError, GoodreadsDataError, GoodreadsBlockedError) as exc:
                    logger.warning("work %s: couldn't fetch its best book %s: %s", work_legacy_id, best_id, exc)
        else:
            best_id = await self._best_book_from_editions_page(work_legacy_id)
            if best_id is None:
                return None
            gql_book = await self._book_of_work(work_legacy_id, best_id)
            if gql_book is None:
                return None

        work = gql_book.get("work") or {}
        author = (gql_book.get("primaryContributorEdge") or {}).get("node") or {}
        author_id = author.get("legacyId") or 0
        inline = [e["node"] for e in (work.get("editions") or {}).get("edges", []) if e and e.get("node")]
        editions = [map_book(gql_book, author_id)] + [map_book(e, author_id) for e in inline]
        payload = map_work(gql_book, editions, author_id)
        # As the work's own payload, its Series are what Readarr links the book through, so
        # they need LinkItems, as in an author payload
        payload["Series"] = _build_series({payload["ForeignId"]: payload})

        if edition_id and edition_id not in {b["ForeignId"] for b in payload["Books"]}:
            # Without the edition the caller needs it would read as not being one of the work's
            if edition_failure:
                raise edition_failure
            if requested is None:
                logger.warning("work %s: requested edition %s is not one of its editions", work_legacy_id, edition_id)
            else:
                added = map_book(requested, author_id)
                payload["Books"].append(added)
                payload["Authors"] = _work_authors(author_id, editions + [added], payload["Books"])

        return payload

    async def _book_of_work(self, work_legacy_id: int, legacy_id: int) -> Optional[dict]:
        """The book node for legacy_id, or None if there is none or it belongs to another work."""
        books = await self.batch_graphql([legacy_id])
        if not books:
            return None
        found = (books[0].get("work") or {}).get("legacyId")
        if found != work_legacy_id:
            logger.warning("work %s: book %s belongs to work %s", work_legacy_id, legacy_id, found)
            return None
        return books[0]

    async def _best_book_from_editions_page(self, work_legacy_id: int) -> Optional[int]:
        """The work's best book from its public editions page, or None if there's no such work."""
        self.check_not_blocked("editions page")
        await self._rate_limiter.acquire()
        page = await self._client.get(
            f"{XML_BASE}/work/editions/{work_legacy_id}",
            headers={"User-Agent": DISCOVERY_UA},
            follow_redirects=True,
        )
        if page.status_code == 404:
            return None
        if page.status_code == 403:
            self.mark_blocked("editions page")
        if _is_waf_challenge(page):
            self.mark_blocked("editions page", "a WAF challenge")
        page.raise_for_status()

        # Every editions page links the work's best book. Anything else, such as a sign-in page,
        # is a failure, not a missing work.
        m = re.search(r"/book/show/(\d+)", page.text) if page.status_code == 200 else None
        if not m:
            raise GoodreadsDataError(f"Goodreads returned HTTP {page.status_code} without editions for work {work_legacy_id}")
        return int(m.group(1))

    async def get_editions_page(
        self, work_kca: str, token: Optional[str]
    ) -> tuple[list[int], Optional[str]]:
        """Fetch one page of edition legacy IDs for a work via GetEditions query.

        Returns (edition_legacy_ids, next_page_token).
        Used by background completion to catch editions truncated in GetBook inline response.
        """
        pagination: dict[str, Any] = {"limit": 20}
        if token:
            pagination["after"] = token

        data = await self.graphql_query(
            _GET_EDITIONS_QUERY,
            {"workId": work_kca, "pagination": pagination},
        )
        editions_data = data.get("getEditions", {})
        edges = editions_data.get("edges", [])
        page_info = editions_data.get("pageInfo", {})

        edition_ids = [
            e["node"]["legacyId"]
            for e in edges
            if e and (e.get("node") or {}).get("legacyId")
        ]
        next_token = (
            page_info.get("nextPageToken") if page_info.get("hasNextPage") else None
        )
        return edition_ids, next_token

    async def fetch_author_fast_path(
        self,
        author_id: int,
        author_name: str,
        author_kca: str,
        author_image_url: str = "",
        author_description: str = "",
        batch_books_fn=None,
    ) -> tuple[dict, Optional[str]]:
        """Run fast path: fetch page 1 of works.

        Returns (partial_author_dict, first_page_next_token).
        The caller passes first_page_next_token to complete_author_background
        so background completion can start from page 2 without re-fetching page 1.

        batch_books_fn is injectable for testing; defaults to self.batch_graphql.
        """
        if batch_books_fn is None:
            # Strict: while book lookups are blocked, the XML author list serves the whole
            # author, 30 books a request, rather than a request per book
            batch_books_fn = self._batch_graphql

        try:
            works_page, first_page_next_token = await self.get_author_works_page(
                kca=author_kca, author_id=author_id, token=None
            )
        except GoodreadsBlockedError:
            return await self._xml_author_fast_path(
                author_id, author_name, author_kca, author_image_url, author_description
            )
        legacy_ids = [w["legacyId"] for w in works_page if w.get("legacyId")]
        try:
            book_results = await batch_books_fn(legacy_ids) if legacy_ids else []
        except GoodreadsBlockedError:
            return await self._xml_author_fast_path(
                author_id, author_name, author_kca, author_image_url, author_description
            )

        # Readarr would take an empty, complete payload for an author with no books, and on a
        # refresh the books are the only source of the name. With more pages to come the
        # payload is partial, and background completion fetches the rest.
        if legacy_ids and not book_results and not first_page_next_token:
            raise GoodreadsDataError(f"none of the {len(legacy_ids)} works of author {author_id} could be fetched")

        # If author_kca is unknown, extract it from the contributor node.id in the
        # first GraphQL result — primaryContributorEdge.node.id IS the KCA.
        if not author_kca and book_results:
            first = book_results[0]
            contrib_node = (first.get("primaryContributorEdge") or {}).get("node") or {}
            extracted_kca = contrib_node.get("id", "")
            if extracted_kca.startswith("kca://"):
                author_kca = extracted_kca

        # If author_name or author_image_url is unknown (e.g. KCA was cached,
        # XML API unavailable), extract from contributor nodes in the GraphQL response.
        if not author_name or not author_image_url:
            for gql_book in book_results:
                contrib_node = (gql_book.get("primaryContributorEdge") or {}).get("node") or {}
                if contrib_node.get("legacyId") == author_id:
                    if not author_name and contrib_node.get("name"):
                        author_name = contrib_node["name"]
                    if not author_image_url and contrib_node.get("profileImageUrl"):
                        author_image_url = contrib_node["profileImageUrl"]
                if author_name and author_image_url:
                    break

        works: list[dict] = []
        for gql_book in book_results:
            work = gql_book.get("work") or {}
            inline_editions = [
                e["node"]
                for e in (work.get("editions") or {}).get("edges", [])
                if e and e.get("node")
            ]
            all_editions = [map_book(gql_book, author_id)] + [
                map_book(e, author_id) for e in inline_editions
            ]
            works.append(map_work(gql_book, all_editions, author_id))

        works_by_id = {w["ForeignId"]: w for w in works}
        author_dict = {
            "ForeignId": author_id,
            "Kca": author_kca,
            "Name": author_name,
            "Description": author_description,
            "ImageUrl": author_image_url,
            "Url": f"https://www.goodreads.com/author/show/{author_id}",
            "Works": works,
            "Series": _build_series(works_by_id),
        }
        return author_dict, first_page_next_token

    async def search(self, query: str) -> list[dict]:
        """Search Goodreads. Tries getSearchSuggestions first; falls back to
        searchResults(field: AUTHOR) for author-name queries that return nothing."""
        # Primary: autocomplete suggestions (works well for book titles and common names)
        try:
            data = await self.graphql_query(_SEARCH_QUERY, {"query": query})
            suggestions = data.get("getSearchSuggestions", {})
            results: list[dict] = []
            for edge in suggestions.get("edges", []):
                node = edge.get("node")
                if not node:
                    continue
                work = node.get("work") or {}
                best_book = work.get("bestBook") or {}
                author_edge = best_book.get("primaryContributorEdge") or {}
                author_node = author_edge.get("node") or {}
                results.append({
                    "BookId": node.get("legacyId", 0),
                    "WorkId": work.get("legacyId", 0),
                    "Author": {"Id": author_node.get("legacyId", 0)},
                })
                self._remember_hit(node.get("legacyId", 0), work.get("legacyId", 0), author_node.get("legacyId", 0),
                                   author_node.get("name") or "", node.get("title") or "",
                                   series=node.get("bookSeries"))
                if "profileImageUrl" in author_node:
                    self._remember_portrait(author_node.get("legacyId", 0), author_node["profileImageUrl"])
            if results:
                return results
        except LookupError:
            pass
        except GoodreadsBlockedError:
            return await self._xml_search(query)

        # Fallback: author-field search (handles full names like "Kathryn Paige Harden"
        # that getSearchSuggestions returns RESOURCE_NOT_FOUND for).
        #
        # Best effort by design. The primary has already produced nothing by this point,
        # so any failure here means "no results", not "search is broken" - previously a
        # Goodreads schema change here surfaced to the user as a hard error.
        try:
            data = await self.graphql_query(_SEARCH_BY_AUTHOR_QUERY, {"query": query})
            edges = data.get("searchResults", {}).get("edges", []) or []
            results = []
            seen_works: set[int] = set()
            for edge in edges:
                node = edge.get("node") or {}
                work_id = (node.get("work") or {}).get("legacyId", 0)
                if not work_id or work_id in seen_works:
                    continue
                seen_works.add(work_id)
                author_node = (node.get("primaryContributorEdge") or {}).get("node") or {}
                results.append({
                    "BookId": node.get("legacyId", 0),
                    "WorkId": work_id,
                    "Author": {"Id": author_node.get("legacyId", 0)},
                })
            return results
        except LookupError:
            return []
        except GoodreadsBlockedError:
            return await self._xml_search(query)
        except Exception as exc:
            logger.warning("Author-field search fallback failed for %r: %s", query, exc)
            return []

    async def complete_author_background(
        self,
        author_id: int,
        partial_data: dict,
        kca: str,
        first_page_next_token: Optional[str] = None,
        google_supplement_fn: Optional[Callable] = None,
        on_progress: Optional[Callable] = None,
    ) -> dict:
        """Fetch pages 2+ of works, complete edition data, run Google Books supplement.

        `first_page_next_token` is the token returned by fetch_author_fast_path.
        If None, page 1 was the only page and no further work pagination occurs.
        For each new work (pages 2+), GetEditions is called to catch editions
        truncated in the inline GetBook response (spec step 8).

        Fixes Bug 3: rreading-glasses' first response is always incomplete.

        Returns the completed author dict.
        """
        works_by_id: dict[int, dict] = {
            w["ForeignId"]: w for w in partial_data.get("Works", [])
        }

        # The first page came from the XML API; the rest does too
        if first_page_next_token and first_page_next_token.startswith("xml:"):
            return await self._finish_from_xml(
                author_id, partial_data, works_by_id, int(first_page_next_token[4:]), on_progress, google_supplement_fn
            )

        # --- Phase 1: collect all remaining work IDs (lightweight — no book details) ---
        # This gives us an accurate filtered total before any detail fetching begins.
        all_pending: list[dict] = []
        token = first_page_next_token
        while token:
            # Blocked partway: the XML author list serves the rest of the author. Any other
            # failure fails the background fetch, which Readarr is told about; delivering the
            # pages so far as complete would make it delete the rest's series links.
            try:
                works_page, token = await self.get_author_works_page(
                    kca=kca, author_id=author_id, token=token
                )
            except GoodreadsBlockedError:
                return await self._finish_from_xml(author_id, partial_data, works_by_id, 1, on_progress, google_supplement_fn)
            for w in works_page:
                if w.get("legacyId") and w["legacyId"] not in works_by_id:
                    all_pending.append(w)

        total_count = len(works_by_id) + len(all_pending)
        logger.info("Author %d: %d in fast-path + %d remaining = %d total authored works",
                    author_id, len(works_by_id), len(all_pending), total_count)

        # --- Phase 2: fetch full details for pending works in batches ---
        async def _enrich_work(gql_book: dict) -> dict:
            """Fetch extra editions for one work and return the completed work dict."""
            work = gql_book.get("work") or {}
            work_kca = work.get("id", "")
            inline_editions = [
                e["node"]
                for e in (work.get("editions") or {}).get("edges", [])
                if e and e.get("node")
            ]
            all_editions = [map_book(gql_book, author_id)] + [
                map_book(e, author_id) for e in inline_editions
            ]

            if work_kca:
                try:
                    inline_ids: set[int] = {
                        e["ForeignId"] for e in all_editions if e.get("ForeignId")
                    }
                    ed_token: Optional[str] = None
                    while True:
                        extra_ids, ed_token = await self.get_editions_page(
                            work_kca, ed_token
                        )
                        extra_to_fetch = [i for i in extra_ids if i not in inline_ids]
                        if extra_to_fetch:
                            # Strict: a blocked lookup skips the extra editions rather than
                            # fetching each from the XML API
                            extra_books = await self._batch_graphql(extra_to_fetch)
                            all_editions.extend(
                                map_book(b, author_id) for b in extra_books
                            )
                            inline_ids.update(extra_to_fetch)
                        if not ed_token:
                            break
                except Exception:
                    logger.debug("getEditions failed for work %s, using inline editions", work_kca)

            return map_work(gql_book, all_editions, author_id)

        batch_size = 20
        for i in range(0, len(all_pending), batch_size):
            batch_items = all_pending[i:i + batch_size]
            batch_ids = [w["legacyId"] for w in batch_items]
            try:
                book_results = await self._batch_graphql(batch_ids)
            except GoodreadsBlockedError:
                # Blocked partway: the XML author list serves the rest of the author
                return await self._finish_from_xml(author_id, partial_data, works_by_id, 1, on_progress, google_supplement_fn)

            # Fetch editions for all works in this batch concurrently.
            enriched = await asyncio.gather(*(_enrich_work(b) for b in book_results))
            for work_dict in enriched:
                works_by_id[work_dict["ForeignId"]] = work_dict
                if on_progress:
                    on_progress(works_by_id, total_count)

        return await self._finish_author(author_id, partial_data, works_by_id, google_supplement_fn)

    async def _finish_author(
        self,
        author_id: int,
        partial_data: dict,
        works_by_id: dict[int, dict],
        google_supplement_fn: Optional[Callable],
    ) -> dict:
        """Supplement ebook editions from Google Books and build the complete author."""
        # Google Books supplement for works with no ebook editions.
        #
        # Skipped when no API key is configured: the volumes endpoint rejects
        # unkeyed requests, so the loop below would issue one guaranteed-failing
        # request per work. That is a minute or more of wall-clock time for a
        # large author, during which on_progress is never called and Readarr's
        # no-progress poll in RefreshAuthorService times out at 300s -- leaving
        # the author with a partial payload and its series deleted.
        # When none of page 1's books could be fetched the name is still unknown; the books
        # fetched since credit the author by name
        author_name = partial_data.get("Name") or _name_from_works(works_by_id.values(), author_id)

        # A title-only Google Books match could attach another author's ebook
        if google_supplement_fn and google_books.has_api_key() and author_name:
            for work_id, work in works_by_id.items():
                has_ebook = any(e.get("IsEbook") for e in work.get("Books", []))
                # Search by the short title: a subtitle in an intitle: query only
                # narrows the match, and Google Books often lists it differently.
                title = work.get("ShortTitle") or work.get("Title")
                if not has_ebook and title:
                    synthetic = await google_supplement_fn(
                        title=title,
                        author=author_name,
                        work_id=work_id,
                        author_foreign_id=author_id,
                    )
                    if synthetic:
                        work["Books"].append(synthetic)

        updated = {**partial_data, "Works": list(works_by_id.values()), "Series": _build_series(works_by_id)}
        if author_name:
            updated["Name"] = author_name
        return updated
