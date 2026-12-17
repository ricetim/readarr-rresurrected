"""Goodreads' XML API, used when its GraphQL API is blocked.

Fixtures are real responses, trimmed: book/show for Good Omens (edition 12067), page 1 of
Andy Weir's author/list (3 of its 30 books; the list has 93), and Terry Pratchett's series/list.
"""
from __future__ import annotations

import asyncio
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
        assert book["Contributors"] == [{"ForeignId": 1654, "Role": "Author", "Name": "Terry Pratchett",
                                         "ImageUrl": "https://images.gr-assets.com/authors/1235562205p5/1654.jpg"}]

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
        assert nodes[0]["primaryContributorEdge"]["node"] == {
            "legacyId": 6540057, "name": "Andy Weir",
            "profileImageUrl": "https://images.gr-assets.com/authors/1382592903p5/6540057.jpg",
        }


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
            query = parse_qs(urlparse(str(request.url)).query)
            assert int(query.get("page", ["1"])[0]) == 1
            # Since 2026-12 Goodreads challenges the page form, /author/list/{id}?format=xml (issue #20)
            assert "format" not in query
            return _xml(AUTHOR_LIST)

        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(side_effect=author_list)
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))
        client = GoodreadsClient(rate=1000)

        author, next_token = await client.fetch_author_fast_path(
            author_id=6540057, author_name="", author_kca="kca://author/v1.W",
        )

        assert author["Name"] == "Andy Weir"
        assert [w["ForeignId"] for w in author["Works"]] == [79106958, 21825181, 56402016]
        assert next_token == "xml:2"
        # author/list gives one of each work's editions; Readarr mustn't delete the others
        assert all(w["EditionsIncomplete"] for w in author["Works"])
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

        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(side_effect=author_list)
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
        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(return_value=_xml(listed))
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
        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(return_value=_xml(AUTHOR_LIST))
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
        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(return_value=_xml(listed))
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


from goodreads import GoodreadsDataError, _parse_date
from goodreads_xml import _date, parse_search


class TestReviewRegressions:
    """Problems found in review of the XML fallback before 11.3.5."""

    def test_titles_leave_out_the_series(self):
        """XML titles carry the series ("Mort (Discworld, #4; Death, #1)"); GraphQL's don't."""
        text = AUTHOR_LIST.replace("<title>Project Hail Mary</title>", "<title>Project Hail Mary (Hail Mary, #1)</title>")
        _name, nodes, _end, _total = parse_author_list(text)
        work = map_work(nodes[0], [map_book(nodes[0], 6540057)], 6540057)
        assert work["Title"] == "Project Hail Mary"
        assert work["Books"][0]["Title"] == "Project Hail Mary"

    def test_a_series_suffix_is_removed_when_there_is_no_title_without_series(self):
        show = BOOK_SHOW.replace(
            "<title>Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch</title>",
            "<title>Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch (Good Omens, #1)</title>")
        node = node_from_book_show(show)
        assert node["title"] == "Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch"
        assert node["titlePrimary"] == "Good Omens"

    def test_search_titles_leave_out_the_series(self):
        hits = parse_search(SEARCH.replace("<title>Project Hail Mary</title>", "<title>Project Hail Mary (Hail Mary, #1)</title>"))
        assert hits[0]["Title"] == "Project Hail Mary"

    @respx.mock
    async def test_switching_to_xml_partway_keeps_the_works_already_fetched(self, monkeypatch):
        """Replacing them with single-edition XML works would make Readarr drop their editions."""
        client = GoodreadsClient(rate=1000)
        gql_work = {"ForeignId": 79106958, "Title": "Project Hail Mary",
                    "Books": [{"ForeignId": i, "Contributors": [{"ForeignId": 6540057}]} for i in (1, 2, 3, 4, 5)], "Series": []}
        partial = {"ForeignId": 6540057, "Name": "Andy Weir", "Works": [gql_work], "Series": []}

        async def works_page(kca, author_id, token):
            return [{"legacyId": 777, "workKca": "kca://work/x"}], None

        async def blocked(ids):
            raise GoodreadsBlockedError("getBookByLegacyId", 900)

        monkeypatch.setattr(client, "get_author_works_page", works_page)
        monkeypatch.setattr(client, "_batch_graphql", blocked)
        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(return_value=_xml(AUTHOR_LIST.replace('total="93"', 'total="30"')))
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))

        done = await client.complete_author_background(6540057, partial, "kca://author/x", first_page_next_token="tok")

        hail_mary = next(w for w in done["Works"] if w["ForeignId"] == 79106958)
        assert [b["ForeignId"] for b in hail_mary["Books"]] == [1, 2, 3, 4, 5]
        await client.close()

    @respx.mock
    async def test_a_later_page_does_not_replace_a_more_rated_listing(self):
        client = GoodreadsClient(rate=1000)
        p1 = AUTHOR_LIST.replace('total="93"', 'total="60"')
        p2 = (AUTHOR_LIST.replace('start="1" end="30" total="93"', 'start="31" end="60" total="60"')
              .replace("<id>54493401</id>", "<id>999</id>")
              .replace("<ratings_count>1963718</ratings_count>", "<ratings_count>5</ratings_count>"))
        pages = iter([_xml(p1), _xml(p2)])
        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(side_effect=lambda request: next(pages))
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))
        works: dict = {}

        await client._xml_author_rest(6540057, works, 1, None)

        assert works[79106958]["Books"][0]["ForeignId"] == 54493401
        await client.close()

    @respx.mock
    @pytest.mark.parametrize("response, error", [
        # Goodreads' firewall challenge, which blocks the endpoint for the cooldown
        (httpx.Response(202, text=""), GoodreadsBlockedError),
        (httpx.Response(200, text="<html>Sign in</html>"), GoodreadsDataError),
        (httpx.Response(404, text=""), GoodreadsDataError),
    ])
    async def test_an_unusable_series_list_fails_the_author(self, response, error):
        """Read as "no series", it would make Readarr delete every series link of the author."""
        client = GoodreadsClient(rate=1000)
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=response)
        with pytest.raises(error):
            await client._xml_author_series(6540057)
        await client.close()

    @respx.mock
    async def test_an_empty_book_answer_is_an_error_not_a_missing_book(self):
        """Read as missing, Readarr would be told the book was removed from Goodreads."""
        client = GoodreadsClient(rate=1000)
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=httpx.Response(202, text=""))
        with pytest.raises(GoodreadsBlockedError):
            await client.batch_graphql([12067])
        await client.close()

    @respx.mock
    async def test_a_blocked_author_name_search_falls_back_to_the_xml_api(self):
        client = GoodreadsClient(rate=1000)
        not_found = {"errors": [{"errorType": "RESOURCE_NOT_FOUND"}]}
        respx.post(GRAPHQL_URL).mock(side_effect=[httpx.Response(200, json=not_found), httpx.Response(200, json=WAF)])
        xml = respx.get(f"{XML_BASE}/search/index.xml").mock(return_value=_xml(SEARCH))

        results = await client.search("Kathryn Paige Harden")

        assert xml.called and results
        assert "searchResults" in client._blocked_until
        await client.close()

    @respx.mock
    async def test_a_blocked_works_listing_partway_switches_to_the_xml_api(self, monkeypatch):
        client = GoodreadsClient(rate=1000)

        async def works_page(kca, author_id, token):
            raise GoodreadsBlockedError("getWorksByContributor", 900)

        monkeypatch.setattr(client, "get_author_works_page", works_page)
        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(return_value=_xml(AUTHOR_LIST.replace('total="93"', 'total="30"')))
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(SERIES_LIST))

        done = await client.complete_author_background(6540057, {"Name": "Andy Weir", "Works": []}, "kca", first_page_next_token="tok")

        assert len(done["Works"]) == 3
        await client.close()

    @respx.mock
    async def test_a_series_list_that_may_be_cut_short_is_flagged(self):
        """series/list stops at 300 entries; a series missing from it may still exist."""
        many = SERIES_LIST.replace("</series_works>", "".join(
            f"<series_work><id>{i}</id><user_position>1</user_position><series><id>{i}</id><title>S{i}</title></series>"
            f"<work><id>{i}</id></work></series_work>" for i in range(1000, 1294)) + "</series_works>")
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(return_value=_xml(AUTHOR_LIST.replace('total="93"', 'total="30"')))
        respx.get(f"{XML_BASE}/series/list/6540057.xml").mock(return_value=_xml(many))
        client = GoodreadsClient(rate=1000)

        author, _ = await client.fetch_author_fast_path(author_id=6540057, author_name="", author_kca="")

        assert author["SeriesIncomplete"] is True
        await client.close()

    @pytest.mark.parametrize("year,month,day,expected", [
        ("2001", "2", "14", "2001-02-14"),
        ("2001", "2", "30", "2001-02-01"),
        ("2001", "13", "1", "2001-01-01"),
        ("20221", "", "", None),
        ("0", "", "", None),
    ])
    def test_dates_are_valid_or_left_out(self, year, month, day, expected):
        assert _date(year, month, day) == expected

    def test_an_invalid_date_string_is_no_date(self):
        assert _parse_date("1950-00-00") == (None, None)

    def test_xml_requests_keep_to_one_a_second(self, monkeypatch):
        """Goodreads' XML API terms allowed one request a second; BOOKINFO_GR_RATE is for GraphQL."""
        monkeypatch.delenv("BOOKINFO_XML_RATE", raising=False)
        client = GoodreadsClient(rate=3)
        assert client._xml_rate_limiter._min_interval >= 1.0


class TestAuthorPortraits:
    """Search results showed no portrait for an author not yet in the library: the authors sent
    with a search carried no picture, though Goodreads' book data has one."""

    def test_xml_books_carry_their_authors_picture(self):
        node = node_from_book_show(BOOK_SHOW)
        work = map_work(node, [map_book(node, 1654)], 1654)

        assert work["Authors"][0]["ImageUrl"] == "https://images.gr-assets.com/authors/1235562205p5/1654.jpg"

    def test_graphql_books_carry_their_authors_picture(self):
        node = node_from_book_show(BOOK_SHOW)
        node["primaryContributorEdge"]["node"] = {"legacyId": 1654, "name": "Terry Pratchett", "profileImageUrl": "https://images.gr-assets.com/authors/x/1654.jpg"}
        work = map_work(node, [map_book(node, 1654)], 1654)

        assert work["Authors"][0]["ImageUrl"] == "https://images.gr-assets.com/authors/x/1654.jpg"

    def test_goodreads_placeholder_pictures_are_left_out(self):
        show = BOOK_SHOW.replace("https://images.gr-assets.com/authors/1235562205p5/1654.jpg", "https://s.gr-assets.com/assets/nophoto/user/u_200x266.png")
        node = node_from_book_show(show)

        assert map_work(node, [map_book(node, 1654)], 1654)["Authors"][0]["ImageUrl"] == ""


class TestOverlappingRequests:
    """book/show takes two to three seconds a book (December 2026), and a search's books were
    asked for one after another; the rate limiter spaces their starts, not their answers."""

    async def test_a_searchs_books_are_asked_for_together(self):
        client = GoodreadsClient(rate=1000)
        in_flight = peak = 0

        async def get(url, params=None):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.05)
            in_flight -= 1
            return httpx.Response(200, text=BOOK_SHOW, request=httpx.Request("GET", url))

        client._client.get = get
        books, failure = await client._xml_books([1, 2, 3])

        assert len(books) == 3 and failure is None
        assert peak == 3
        await client.close()

    async def test_requests_waiting_behind_a_block_are_not_sent(self):
        client = GoodreadsClient(rate=10)
        sent = []

        async def get(url, params=None):
            sent.append(url)
            await asyncio.sleep(0.01)
            return httpx.Response(403, text="Forbidden", request=httpx.Request("GET", url))

        client._client.get = get
        with pytest.raises(GoodreadsBlockedError):
            await client._xml_books([1, 2, 3])

        assert len(sent) == 1
        await client.close()


CHALLENGE = httpx.Response(202, text="", headers={"x-amzn-waf-action": "challenge"})


class TestChallenges:
    """Since 2026-12-14 Goodreads answers some page URLs with a firewall challenge (HTTP 202,
    x-amzn-waf-action: challenge) that only a browser passes (issue #20). A challenge blocks its
    endpoint for the cooldown instead of being asked again by every refresh."""

    def test_an_endpoint_is_named_without_its_ids(self):
        from goodreads import _xml_endpoint

        assert _xml_endpoint("/author/list/2522.xml") == "xml author/list"
        assert _xml_endpoint("/book/show/12067.xml") == "xml book/show"
        assert _xml_endpoint("/search/index.xml") == "xml search/index"

    @respx.mock
    async def test_a_challenge_blocks_only_its_endpoint(self):
        author_list = respx.get(f"{XML_BASE}/author/list/6540057.xml").mock(return_value=CHALLENGE)
        book_show = respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=_xml(BOOK_SHOW))
        client = GoodreadsClient(rate=1000)

        for _ in range(2):
            with pytest.raises(GoodreadsBlockedError) as blocked:
                await client._xml_author_page(6540057, 1)
        books, failure = await client._xml_books([12067])

        assert author_list.call_count == 1
        assert blocked.value.reason == "a WAF challenge"
        assert book_show.called and len(books) == 1 and failure is None
        await client.close()

    @respx.mock
    async def test_a_challenged_editions_page_is_not_asked_again(self):
        page = respx.get(f"{XML_BASE}/work/editions/817").mock(return_value=CHALLENGE)
        client = GoodreadsClient(rate=1000)

        for _ in range(2):
            with pytest.raises(GoodreadsBlockedError):
                await client.get_work(817)

        assert page.call_count == 1
        await client.close()

    @respx.mock
    async def test_a_challenged_series_is_an_error_not_a_parse_failure(self):
        respx.get(f"{XML_BASE}/series/show/40650.xml").mock(return_value=CHALLENGE)
        client = GoodreadsClient(rate=1000)

        with pytest.raises(GoodreadsBlockedError):
            await client.get_series(40650)
        await client.close()


class TestEditionsIncomplete:
    """A work from Goodreads' XML API carries one or two of its editions, and Readarr deleted every
    other edition it had that wasn't monitored, added by hand or holding files (issue #20)."""

    def test_a_work_without_its_editions_says_so(self):
        node = node_from_book_show(BOOK_SHOW)
        assert map_work(node, [map_book(node, 1654)], 1654)["EditionsIncomplete"] is True

    def test_a_work_with_its_editions_does_not(self):
        node = node_from_book_show(BOOK_SHOW)
        node["work"]["editions"] = {"edges": [{"node": dict(node)}]}
        assert map_work(node, [map_book(node, 1654)], 1654)["EditionsIncomplete"] is False


# The fixture's work's best book, as another edition: no original title, so the work is named
# after whichever book it was built from
BEST_BOOK = (BOOK_SHOW.replace("<id>12067</id>", "<id>12070</id>", 1)
             .replace("<title>Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch</title>", "<title>Good Omens</title>", 1)
             .replace("<original_title>Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch</original_title>", "<original_title></original_title>"))
TRANSLATION = BOOK_SHOW.replace("<original_title>Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch</original_title>", "<original_title></original_title>")


class TestWorkFromItsEdition:
    """Since 2026-12 Goodreads challenges the work's editions page, which /work read only for its
    best book; the edition Readarr sends names it (issue #20)."""

    @respx.mock
    async def test_a_work_comes_from_the_requested_edition_and_its_best_book(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        editions_page = respx.get(f"{XML_BASE}/work/editions/4110990").mock(return_value=CHALLENGE)
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=_xml(TRANSLATION))
        respx.get(f"{XML_BASE}/book/show/12070.xml").mock(return_value=_xml(BEST_BOOK))
        client = GoodreadsClient(rate=1000)

        work = await client.get_work(4110990, 12067)

        assert not editions_page.called
        assert [b["ForeignId"] for b in work["Books"]] == [12070, 12067]
        # Named after the best book, not the edition asked for, which may be a translation
        assert work["Title"] == "Good Omens"
        assert work["EditionsIncomplete"] is True
        await client.close()

    @respx.mock
    async def test_the_requested_edition_serves_when_the_best_book_fails(self):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=_xml(BOOK_SHOW))
        respx.get(f"{XML_BASE}/book/show/12070.xml").mock(return_value=httpx.Response(503, text="<html>unexpected error</html>"))
        client = GoodreadsClient(rate=1000)
        client.xml_retry_delay = 0

        work = await client.get_work(4110990, 12067)

        assert [b["ForeignId"] for b in work["Books"]] == [12067]
        await client.close()

    @respx.mock
    @pytest.mark.parametrize("answer", [
        httpx.Response(200, text=BOOK_SHOW.replace("<id type=\"integer\">4110990</id>", "<id type=\"integer\">999</id>")),
        httpx.Response(404, text="not found"),
        httpx.Response(503, text="<html>unexpected error</html>"),
    ])
    async def test_an_unusable_edition_falls_back_to_the_editions_page(self, answer):
        """An edition of another work, a missing one or a failure isn't the work being missing."""
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=answer)
        editions_page = respx.get(f"{XML_BASE}/work/editions/4110990").mock(return_value=CHALLENGE)
        client = GoodreadsClient(rate=1000)
        client.xml_retry_delay = 0

        with pytest.raises(GoodreadsBlockedError):
            await client.get_work(4110990, 12067)

        assert editions_page.called
        await client.close()

    @respx.mock
    async def test_a_made_up_google_books_edition_is_not_looked_up(self):
        """Its id, read as a Goodreads id, names some other book."""
        from google_books import _synthetic_foreign_id

        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        book_show = respx.get(url__regex=rf"{XML_BASE}/book/show/.*").mock(return_value=_xml(BOOK_SHOW))
        respx.get(f"{XML_BASE}/work/editions/4110990").mock(return_value=CHALLENGE)
        client = GoodreadsClient(rate=1000)

        with pytest.raises(GoodreadsBlockedError):
            await client.get_work(4110990, _synthetic_foreign_id(4110990))

        assert not book_show.called
        await client.close()

    @respx.mock
    async def test_an_edition_that_fails_fails_the_work_rather_than_being_left_out(self):
        """Left out, Readarr would report the edition as not being one of the work's."""
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(200, json=WAF))
        respx.get(f"{XML_BASE}/book/show/12067.xml").mock(return_value=httpx.Response(503, text="<html>unexpected error</html>"))
        respx.get(f"{XML_BASE}/work/editions/4110990").mock(return_value=httpx.Response(200, text='<a href="/book/show/12070.Good_Omens">'))
        respx.get(f"{XML_BASE}/book/show/12070.xml").mock(return_value=_xml(BEST_BOOK))
        client = GoodreadsClient(rate=1000)
        client.xml_retry_delay = 0

        with pytest.raises(httpx.HTTPStatusError):
            await client.get_work(4110990, 12067)
        await client.close()
