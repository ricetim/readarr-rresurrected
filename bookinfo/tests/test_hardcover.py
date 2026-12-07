"""Hardcover, for a search result's book details when neither Goodreads API returns them.

Hardcover records each edition's Goodreads id, so a book is found by the edition Goodreads'
search returned, with that edition's own ISBN, format, language and cover. It has no Goodreads
work, author or series ids, so those come from the search hit, and series are left out.
The fixture is a real response for Project Hail Mary (54493401) and Good Omens (12067).
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from goodreads import GRAPHQL_URL, XML_BASE, GoodreadsClient
from hardcover import API_URL, HardcoverClient
from open_library import SEARCH_URL, OpenLibraryClient

FIXTURES = Path(__file__).parent / "fixtures"
MAPPINGS = json.loads((FIXTURES / "hardcover_mappings_54493401_12067.json").read_text())
WAF = {"errors": [{"errorType": "WAFForbiddenException", "message": "403 Forbidden"}]}

HINTS = {
    54493401: {"work_id": 79106958, "author_id": 6540057, "author_name": "Andy Weir", "title": "Project Hail Mary"},
    12067: {"work_id": 4110990, "author_id": 1654, "author_name": "Terry Pratchett",
            "title": "Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch"},
}


class TestBookNodes:
    @respx.mock
    async def test_finds_editions_by_their_goodreads_ids_in_one_request(self):
        route = respx.post(API_URL).mock(return_value=httpx.Response(200, json=MAPPINGS))
        hc = HardcoverClient("hc_test", rate=1000)

        nodes = await hc.book_nodes([54493401, 12067], HINTS)

        assert route.call_count == 1
        assert json.loads(route.calls[0].request.content)["variables"]["ids"] == ["54493401", "12067"]
        assert route.calls[0].request.headers["authorization"] == "Bearer hc_test"
        hail_mary = nodes[54493401]
        assert hail_mary["work"]["legacyId"] == 79106958
        assert hail_mary["primaryContributorEdge"]["node"] == {"legacyId": 6540057, "name": "Andy Weir"}
        assert hail_mary["details"]["isbn13"] == "9780593135204"
        assert hail_mary["details"]["format"] == "Hardcover"
        assert hail_mary["details"]["language"]["name"] == "English"
        assert hail_mary["details"]["numPages"] == 476
        assert hail_mary["details"]["publicationTime"] == "2021-05-04"
        assert hail_mary["imageUrl"].startswith("https://assets.hardcover.app/")
        assert hail_mary["stats"]["ratingsCount"] == 9697
        # Hardcover's series ids aren't Goodreads'; Readarr would file them as other series
        assert hail_mary["bookSeries"] == []
        await hc.close()

    @respx.mock
    async def test_books_without_a_hint_are_not_asked_for(self):
        route = respx.post(API_URL).mock(return_value=httpx.Response(200, json=MAPPINGS))
        hc = HardcoverClient("hc_test", rate=1000)

        assert await hc.book_nodes([1], {}) == {}
        assert not route.called
        await hc.close()

    @respx.mock
    async def test_a_rejected_api_key_is_reported_once_and_not_used_again(self):
        route = respx.post(API_URL).mock(return_value=httpx.Response(401, json={"error": "invalid_token"}))
        hc = HardcoverClient("hc_test", rate=1000)

        assert await hc.book_nodes([54493401], HINTS) == {}
        assert await hc.book_nodes([54493401], HINTS) == {}
        assert route.call_count == 1
        await hc.close()

    async def test_the_api_key_may_carry_its_bearer_prefix(self):
        hc = HardcoverClient("Bearer hc_test", rate=1000)
        assert hc._client.headers["authorization"] == "Bearer hc_test"
        await hc.close()


class TestBeforeOpenLibrary:
    @respx.mock
    async def test_a_search_result_neither_goodreads_api_returns_comes_from_hardcover(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(url__regex=rf"{XML_BASE}/book/show/.*").mock(return_value=httpx.Response(404, text="not found"))
        respx.post(API_URL).mock(return_value=httpx.Response(200, json=MAPPINGS))
        open_library = respx.get(SEARCH_URL).mock(return_value=httpx.Response(200, json={"docs": []}))
        client = GoodreadsClient(rate=1000)
        client.hardcover = HardcoverClient("hc_test", rate=1000)
        client.open_library = OpenLibraryClient(rate=1000)
        for edition, hint in HINTS.items():
            client._remember_hit(edition, hint["work_id"], hint["author_id"], hint["author_name"], hint["title"])

        books = await client.batch_graphql([54493401, 12067])

        assert [(b["legacyId"], b["work"]["legacyId"]) for b in books] == [(54493401, 79106958), (12067, 4110990)]
        assert not open_library.called
        await client.close()


class TestWhenTheXmlApiErrs:
    """Goodreads' XML API answers some books with a 503 error page every time (Project Hail Mary's
    editions, December 2026); one such book failed the whole search before Hardcover was asked."""

    @respx.mock
    async def test_a_book_the_xml_api_fails_on_comes_from_hardcover(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/54493401.xml").mock(return_value=httpx.Response(503, text="<html>unexpected error</html>"))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=httpx.Response(200, text=(FIXTURES / "xml_book_show_12067.xml").read_text()))
        respx.post(API_URL).mock(return_value=httpx.Response(200, json=MAPPINGS))
        client = GoodreadsClient(rate=1000)
        client.xml_retry_delay = 0
        client.hardcover = HardcoverClient("hc_test", rate=1000)
        for edition, hint in HINTS.items():
            client._remember_hit(edition, hint["work_id"], hint["author_id"], hint["author_name"], hint["title"])

        books = await client.batch_graphql([54493401, 12067])

        assert [b["legacyId"] for b in books] == [54493401, 12067]
        await client.close()

    @respx.mock
    async def test_the_books_that_came_back_are_kept_when_others_fail(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/54493401.xml").mock(return_value=httpx.Response(503, text="<html>unexpected error</html>"))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=httpx.Response(200, text=(FIXTURES / "xml_book_show_12067.xml").read_text()))
        respx.get(SEARCH_URL).mock(return_value=httpx.Response(200, json={"docs": []}))
        client = GoodreadsClient(rate=1000)
        client.xml_retry_delay = 0
        client.open_library = OpenLibraryClient(rate=1000)

        books = await client.batch_graphql([54493401, 12067])

        assert [b["legacyId"] for b in books] == [12067]
        await client.close()

    @respx.mock
    async def test_nothing_coming_back_is_still_an_error(self):
        """Readarr reads an empty answer for a single book as the book having been removed."""
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/54493401.xml").mock(return_value=httpx.Response(503, text="<html>unexpected error</html>"))
        client = GoodreadsClient(rate=1000)
        client.xml_retry_delay = 0

        with pytest.raises(httpx.HTTPStatusError):
            await client.batch_graphql([54493401])
        await client.close()
