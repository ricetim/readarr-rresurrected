"""Goodreads' XML API, used when its GraphQL API is blocked.

Fixtures are real responses, trimmed: book/show for Good Omens (edition 12067), page 1 of
Andy Weir's author/list (3 of its 30 books; the list has 93), and Terry Pratchett's series/list.
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from goodreads import GRAPHQL_URL, XML_BASE, GoodreadsBlockedError, GoodreadsClient, map_book, map_work
from goodreads_xml import node_from_book_show, parse_author_list, series_by_work

FIXTURES = Path(__file__).parent / "fixtures"
BOOK_SHOW = (FIXTURES / "xml_book_show_12067.xml").read_text()
AUTHOR_LIST = (FIXTURES / "xml_author_list_6540057_p1.xml").read_text()
SERIES_LIST = (FIXTURES / "xml_series_list_1654.xml").read_text()

WAF = {"errors": [{"errorType": "WAFForbiddenException", "message": "403 Forbidden"}]}


def _xml(text: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "application/xml"})


class TestBookShow:
    def test_maps_an_edition_like_the_graphql_api(self):
        node = node_from_book_show(BOOK_SHOW)
        book = map_book(node, 1654)

        assert book["ForeignId"] == 12067
        assert book["Title"] == "Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch"
        assert book["Format"] == "Paperback"
        assert book["Language"] == "English"
        assert book["NumPages"] == 491
        assert book["Asin"] == "B0054LJGWS"
        assert book["RatingCount"] == 711760
        assert book["AverageRating"] == 4.25
        assert book["ReleaseDate"].startswith("2006-11-28")
        assert book["Contributors"] == [{"ForeignId": 1654, "Role": "Author", "Name": "Terry Pratchett"}]

    def test_maps_the_work(self):
        node = node_from_book_show(BOOK_SHOW)
        work = map_work(node, [map_book(node, 1654)], 1654)

        assert work["ForeignId"] == 4110990
        assert work["Title"] == "Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch"
        assert work["ReleaseDate"].startswith("1990-05-10")
        assert [a["ForeignId"] for a in work["Authors"]] == [1654]

    def test_unparseable_response_is_none(self):
        assert node_from_book_show("<html>Goodreads - unexpected error</html>") is None


class TestAuthorList:
    def test_reads_the_name_books_and_paging(self):
        name, nodes, end, total = parse_author_list(AUTHOR_LIST)

        assert name == "Andy Weir"
        assert (end, total) == (30, 93)
        assert [n["legacyId"] for n in nodes] == [54493401, 18007564, 34928122]
        assert [n["work"]["legacyId"] for n in nodes] == [79106958, 21825181, 56402016]
        assert nodes[0]["titlePrimary"] == "Project Hail Mary"
        assert nodes[0]["primaryContributorEdge"]["node"] == {"legacyId": 6540057, "name": "Andy Weir"}


class TestSeriesList:
    def test_links_works_to_their_series(self):
        series = series_by_work(SERIES_LIST)

        assert series[2817985] == [{
            "series": {"webUrl": "https://www.goodreads.com/series/176151", "title": "Comic Tales of Fantasy"},
            "seriesPlacement": "1",
        }]


class TestFallbackWhenGraphqlIsBlocked:
    @respx.mock
    async def test_book_lookups_come_from_the_xml_api(self):
        graphql = respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=_xml(BOOK_SHOW))
        client = GoodreadsClient(rate=1000)

        books = await client.batch_graphql([12067])
        again = await client.batch_graphql([12067])

        assert [b["legacyId"] for b in books] == [12067]
        assert books[0]["work"]["legacyId"] == 4110990
        assert len(again) == 1
        assert graphql.call_count == 1  # the block is remembered; the XML API answers meanwhile
        await client.close()

    @respx.mock
    async def test_goodreads_error_pages_are_retried(self):
        """book/show sometimes answers 503 with an "unexpected error" page."""
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(side_effect=[
            httpx.Response(503, text="<html>Goodreads - unexpected error</html>"),
            _xml(BOOK_SHOW),
        ])
        client = GoodreadsClient(rate=1000)
        client.xml_retry_delay = 0

        books = await client.batch_graphql([12067])

        assert [b["legacyId"] for b in books] == [12067]
        await client.close()

    @respx.mock
    async def test_a_book_the_xml_api_does_not_have_is_left_out(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=_xml(BOOK_SHOW))
        respx.get(f"{XML_BASE}/book/show/1.xml").mock(return_value=httpx.Response(404, text="not found"))
        client = GoodreadsClient(rate=1000)

        books = await client.batch_graphql([1, 12067])

        assert [b["legacyId"] for b in books] == [12067]
        await client.close()

    @respx.mock
    async def test_both_apis_blocked_is_reported(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=httpx.Response(403, text="Forbidden"))
        client = GoodreadsClient(rate=1000)

        with pytest.raises(GoodreadsBlockedError):
            await client.batch_graphql([12067])
        await client.close()

    @respx.mock
    async def test_an_author_comes_from_the_author_list(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))

        def author_list(request):
            page = int(parse_qs(urlparse(str(request.url)).query).get("page", ["1"])[0])
            assert page == 1
            return _xml(AUTHOR_LIST)

        respx.get(f"{XML_BASE}/author/list/6540057").mock(side_effect=author_list)
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))
        client = GoodreadsClient(rate=1000)

        author, next_token = await client.fetch_author_fast_path(
            author_id=6540057, author_name="", author_kca="kca://author/v1.W",
        )

        assert author["Name"] == "Andy Weir"
        assert [w["ForeignId"] for w in author["Works"]] == [79106958, 21825181, 56402016]
        assert next_token == "xml:2"
        await client.close()

    @respx.mock
    async def test_the_rest_of_an_author_comes_from_later_pages(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        pages = {
            2: AUTHOR_LIST.replace('start="1" end="30"', 'start="31" end="93"')
                          .replace("<id>54493401</id>", "<id>1</id>").replace("<id>79106958</id>", "<id>11</id>")
                          .replace("<id>18007564</id>", "<id>2</id>").replace("<id>21825181</id>", "<id>12</id>")
                          .replace("<id>34928122</id>", "<id>3</id>").replace("<id>56402016</id>", "<id>13</id>"),
        }
        requested = []

        def author_list(request):
            page = int(parse_qs(urlparse(str(request.url)).query).get("page", ["1"])[0])
            requested.append(page)
            return _xml(pages[page])

        respx.get(f"{XML_BASE}/author/list/6540057").mock(side_effect=author_list)
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))
        client = GoodreadsClient(rate=1000)
        partial = {"ForeignId": 6540057, "Name": "Andy Weir", "Works": [{"ForeignId": 79106958, "Title": "Project Hail Mary", "Books": []}], "Series": []}

        complete = await client.complete_author_background(
            author_id=6540057, partial_data=partial, kca="kca://author/v1.W", first_page_next_token="xml:2",
        )

        assert requested == [2]
        assert sorted(w["ForeignId"] for w in complete["Works"]) == [11, 12, 13, 79106958]
        await client.close()

    @respx.mock
    async def test_series_from_the_series_list_reach_the_author(self):
        """Without them, a refresh would read the author as having no series and drop the links."""
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        listed = AUTHOR_LIST.replace("<id>79106958</id>", "<id>2817985</id>")
        respx.get(f"{XML_BASE}/author/list/6540057").mock(return_value=_xml(listed))
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))
        client = GoodreadsClient(rate=1000)

        author, _ = await client.fetch_author_fast_path(author_id=6540057, author_name="", author_kca="")

        assert [(s["ForeignId"], [li["ForeignWorkId"] for li in s["LinkItems"]]) for s in author["Series"]] == [(176151, [2817985])]
        await client.close()


class TestAuthorWhenOnlyBookQueriesAreBlocked:
    """Goodreads still answers getWorksByContributor; only book lookups are blocked. Looking
    each book up in the XML API would cost a request per book, the author list 30 at a time."""

    @respx.mock
    async def test_the_author_list_is_used_instead_of_a_request_per_book(self):
        works_page = {"data": {"getWorksByContributor": {
            "edges": [{"node": {"id": "kca://work/v1.W1", "bestBook": {
                "legacyId": 54493401,
                "primaryContributorEdge": {"role": "Author", "node": {"legacyId": 6540057}},
                "secondaryContributorEdges": [],
            }}}],
            "pageInfo": {"hasNextPage": True, "nextPageToken": "t2"},
        }}}

        def graphql(request):
            if "getWorksByContributor" in json.loads(request.content)["query"]:
                return httpx.Response(200, json=works_page)
            return httpx.Response(200, json=WAF)

        respx.post(GRAPHQL_URL).mock(side_effect=graphql)
        book_show = respx.get(url__regex=rf"{XML_BASE}/book/show/.*").mock(return_value=_xml(BOOK_SHOW))
        respx.get(f"{XML_BASE}/author/list/6540057").mock(return_value=_xml(AUTHOR_LIST))
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))
        client = GoodreadsClient(rate=1000)

        author, next_token = await client.fetch_author_fast_path(author_id=6540057, author_name="", author_kca="kca://author/v1.W")

        assert [w["ForeignId"] for w in author["Works"]] == [79106958, 21825181, 56402016]
        assert next_token == "xml:2"
        assert not book_show.called
        await client.close()


AUTHOR_SHOW = (FIXTURES / "xml_author_show_1654.xml").read_text()


class TestAuthorProfile:
    @respx.mock
    async def test_reads_the_dates_of_birth_and_death(self):
        """An author known to be dead won't publish again; Readarr refreshes them less often."""
        respx.get(f"{XML_BASE}/author/show/1654.xml").mock(return_value=_xml(AUTHOR_SHOW))
        client = GoodreadsClient(rate=1000)

        profile = await client.author_profile(1654)

        assert profile["name"] == "Terry Pratchett"
        assert profile["born"] == "1948-04-28T07:00:00Z"
        assert profile["died"] == "2015-03-12T07:00:00Z"
        assert profile["kca"].startswith("kca://author/")
        await client.close()


SEARCH = (FIXTURES / "xml_search_phm.xml").read_text()


class TestSearchWhenGraphqlIsBlocked:
    @respx.mock
    async def test_search_comes_from_the_xml_api(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/search/index.xml").mock(return_value=_xml(SEARCH))
        client = GoodreadsClient(rate=1000)

        results = await client.search("project hail mary")

        assert results == [
            {"BookId": 54493401, "WorkId": 79106958, "Author": {"Id": 6540057}},
            {"BookId": 119255205, "WorkId": 91054370, "Author": {"Id": 6540057}},
            {"BookId": 58007522, "WorkId": 90898733, "Author": {"Id": 21121760}},
        ]
        await client.close()


class TestLanguagesOfTranslatedWorks:
    """author/list gives no language, and Goodreads files some translations as works of their own;
    without a language Readarr's metadata profile can't filter them out."""

    @respx.mock
    async def test_a_title_with_non_ascii_letters_gets_its_language_from_book_show(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        listed = AUTHOR_LIST.replace("<title>Artemis</title>", "<title>Ledigs legendäres Lesevergnügen</title>") \
                            .replace("<title_without_series>Artemis</title_without_series>", "<title_without_series>Ledigs legendäres Lesevergnügen</title_without_series>")
        respx.get(f"{XML_BASE}/author/list/6540057").mock(return_value=_xml(listed))
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))
        german = BOOK_SHOW.replace("<language_code>eng</language_code>", "<language_code>ger</language_code>")
        book_show = respx.get(url__regex=rf"{XML_BASE}/book/show/.*").mock(return_value=_xml(german))
        client = GoodreadsClient(rate=1000)

        author, _ = await client.fetch_author_fast_path(author_id=6540057, author_name="", author_kca="")

        languages = {w["Title"]: w["Books"][0]["Language"] for w in author["Works"]}
        assert languages["Ledigs legendäres Lesevergnügen"] == "German"
        assert languages["Project Hail Mary"] == ""
        assert book_show.call_count == 1
        await client.close()
