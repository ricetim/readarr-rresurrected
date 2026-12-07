"""Open Library, the last resort for a search result's book details.

Used only when neither Goodreads API has the book. Goodreads' search gives the work, author
and their names; Open Library confirms the book and adds a cover and first publication year.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from goodreads import GRAPHQL_URL, XML_BASE, GoodreadsClient
from open_library import SEARCH_URL, OpenLibraryClient

FIXTURES = Path(__file__).parent / "fixtures"
BY_GOODREADS_ID = json.loads((FIXTURES / "ol_search_gr_12067.json").read_text())
BY_TITLE = json.loads((FIXTURES / "ol_search_title_phm.json").read_text())
NOTHING = {"numFound": 0, "docs": []}
WAF = {"errors": [{"errorType": "WAFForbiddenException", "message": "403 Forbidden"}]}

GOOD_OMENS = {"work_id": 4110990, "author_id": 1654, "author_name": "Terry Pratchett",
              "title": "Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch"}
HAIL_MARY = {"work_id": 79106958, "author_id": 6540057, "author_name": "Andy Weir", "title": "Project Hail Mary"}


def _search(request) -> str:
    return dict(request.url.params).get("q") or f"title={request.url.params.get('title')}"


class TestFindingTheBook:
    @respx.mock
    async def test_by_goodreads_edition_id(self):
        respx.get(SEARCH_URL).mock(return_value=httpx.Response(200, json=BY_GOODREADS_ID))
        ol = OpenLibraryClient(rate=1000)

        node = await ol.book_node(12067, GOOD_OMENS)

        assert node["legacyId"] == 12067
        assert node["work"]["legacyId"] == 4110990
        assert node["primaryContributorEdge"]["node"] == {"legacyId": 1654, "name": "Terry Pratchett"}
        assert node["title"] == GOOD_OMENS["title"]
        assert node["imageUrl"] == "https://covers.openlibrary.org/b/id/10482258-L.jpg"
        assert node["work"]["details"]["publicationTime"] == "1990-01-01"
        # Open Library pools every edition's ISBNs and languages; none is known to be this one's
        assert node["details"]["isbn13"] == ""
        assert node["details"]["language"]["name"] == ""
        await ol.close()

    @respx.mock
    async def test_by_title_and_author_when_the_id_is_unknown(self):
        def respond(request):
            return httpx.Response(200, json=NOTHING if request.url.params.get("q") else BY_TITLE)

        respx.get(SEARCH_URL).mock(side_effect=respond)
        ol = OpenLibraryClient(rate=1000)

        node = await ol.book_node(54493401, HAIL_MARY)

        assert node["legacyId"] == 54493401
        assert node["work"]["legacyId"] == 79106958
        assert node["work"]["details"]["publicationTime"] == "2021-01-01"
        await ol.close()

    @respx.mock
    async def test_a_different_book_by_the_author_is_not_taken(self):
        other = {**BY_TITLE, "docs": [d for d in BY_TITLE["docs"] if d["title"] != "Project Hail Mary"]}

        def respond(request):
            return httpx.Response(200, json=NOTHING if request.url.params.get("q") else other)

        respx.get(SEARCH_URL).mock(side_effect=respond)
        ol = OpenLibraryClient(rate=1000)

        assert await ol.book_node(54493401, HAIL_MARY) is None
        await ol.close()

    @respx.mock
    async def test_identifies_itself(self):
        """Open Library asks API clients for a User-Agent naming the app and a contact."""
        route = respx.get(SEARCH_URL).mock(return_value=httpx.Response(200, json=BY_GOODREADS_ID))
        ol = OpenLibraryClient(rate=1000)

        await ol.book_node(12067, GOOD_OMENS)

        assert "readarr-rresurrected" in route.calls[0].request.headers["user-agent"]
        await ol.close()


class TestAsTheLastResort:
    @respx.mock
    async def test_a_search_result_neither_goodreads_api_returns_comes_from_open_library(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/search/index.xml").mock(return_value=httpx.Response(200, text=(FIXTURES / "xml_search_phm.xml").read_text()))
        respx.get(url__regex=rf"{XML_BASE}/book/show/.*").mock(return_value=httpx.Response(404, text="not found"))
        respx.get(SEARCH_URL).mock(side_effect=lambda r: httpx.Response(200, json=NOTHING if r.url.params.get("q") else BY_TITLE))
        client = GoodreadsClient(rate=1000)
        client.open_library = OpenLibraryClient(rate=1000)

        await client.search("project hail mary")
        books = await client.batch_graphql([54493401])

        assert [(b["legacyId"], b["work"]["legacyId"]) for b in books] == [(54493401, 79106958)]
        await client.close()

    @respx.mock
    async def test_a_book_not_from_a_search_is_not_looked_up(self):
        """Without Goodreads' work and author ids an Open Library book can't be filed."""
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(url__regex=rf"{XML_BASE}/book/show/.*").mock(return_value=httpx.Response(404, text="not found"))
        ol_route = respx.get(SEARCH_URL).mock(return_value=httpx.Response(200, json=BY_TITLE))
        client = GoodreadsClient(rate=1000)
        client.open_library = OpenLibraryClient(rate=1000)

        assert await client.batch_graphql([54493401]) == []
        assert not ol_route.called
        await client.close()
