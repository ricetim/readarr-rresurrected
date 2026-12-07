"""Goodreads' XML API, used when its GraphQL API is blocked.

Since 2026-12-03 Goodreads' firewall rejects GraphQL book and author queries from non-browser
clients. Its older XML API, keyed and documented, still answers. Its responses are turned into
nodes shaped like the GraphQL API's, so the existing mapping (map_book, map_work, _build_series)
serves both. The XML API has no inline editions, so works come with the one edition looked up.
"""
from __future__ import annotations

import datetime
import logging
import re
import xml.etree.ElementTree as ET
from typing import Optional

logger = logging.getLogger(__name__)

# language_code is ISO 639-2; the GraphQL API gave the language's name
LANGUAGES = {
    "eng": "English", "en-US": "English", "en-GB": "English", "spa": "Spanish", "fre": "French",
    "fra": "French", "ger": "German", "deu": "German", "ita": "Italian", "por": "Portuguese",
    "dut": "Dutch", "nld": "Dutch", "swe": "Swedish", "nor": "Norwegian", "dan": "Danish",
    "fin": "Finnish", "pol": "Polish", "rus": "Russian", "jpn": "Japanese", "chi": "Chinese",
    "zho": "Chinese", "kor": "Korean", "ara": "Arabic", "tur": "Turkish", "gre": "Greek",
    "ell": "Greek", "heb": "Hebrew", "cze": "Czech", "ces": "Czech", "hun": "Hungarian",
}


def _text(el: Optional[ET.Element], tag: str) -> str:
    if el is None:
        return ""
    return (el.findtext(tag) or "").strip()


def _int(value: str) -> Optional[int]:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# The XML API's titles carry the series, "Mort (Discworld, #4; Death, #1)"; GraphQL's don't
_SERIES_SUFFIX = re.compile(r"\s*\([^()]*#\s*[\d.]+[^()]*\)\s*$")


def _strip_series(title: str) -> str:
    return _SERIES_SUFFIX.sub("", title).strip()


def _date(year: str, month: str, day: str) -> Optional[str]:
    """A valid ISO date, which goodreads._parse_date accepts like the GraphQL API's timestamps.

    An impossible day or month falls back to the month or year rather than to a date Readarr
    can't parse, which it would read as year 1.
    """
    y = _int(year)
    if not y or not 1 <= y <= 2100:
        return None
    m, d = _int(month) or 1, _int(day) or 1
    for mm, dd in ((m, d), (m, 1), (1, 1)):
        try:
            return datetime.date(y, mm, dd).isoformat()
        except ValueError:
            continue
    return None


def _parse(text: str) -> Optional[ET.Element]:
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        # Goodreads' error pages are HTML with entities XML doesn't define
        return None


def _primary_author(book: ET.Element) -> dict:
    authors = book.find("authors")
    entries = list(authors) if authors is not None else []
    # The first author without a role (illustrator, translator, ...) is the primary one
    primary = next((a for a in entries if not _text(a, "role")), entries[0] if entries else None)
    return {
        "legacyId": _int(_text(primary, "id")) or 0,
        "name": _text(primary, "name"),
        "profileImageUrl": _text(primary, "image_url"),
    }


def _series_works(book: ET.Element) -> list[dict]:
    entries = book.find("series_works")
    return [
        _series_entry(_text(sw.find("series"), "id"), _text(sw.find("series"), "title"), _text(sw, "user_position"))
        for sw in (list(entries) if entries is not None else [])
        if _text(sw.find("series"), "id")
    ]


def _series_entry(series_id: str, title: str, position: str) -> dict:
    return {
        "series": {"webUrl": f"https://www.goodreads.com/series/{series_id}", "title": title},
        "seriesPlacement": position,
    }


def _node(book: ET.Element, series: Optional[list[dict]] = None) -> dict:
    """A GraphQL-shaped book node from a <book> of book/show or author/list."""
    legacy_id = _int(_text(book, "id")) or 0
    title = _text(book, "title_without_series") or _strip_series(_text(book, "title"))
    primary = _primary_author(book)
    average = _float(_text(book, "average_rating"))
    ratings = _int(_text(book, "ratings_count")) or 0
    released = _date(_text(book, "publication_year"), _text(book, "publication_month"), _text(book, "publication_day"))
    language = _text(book, "language_code")
    image = _text(book, "large_image_url") or _text(book, "image_url")

    work = book.find("work")
    work_id = _int(_text(work, "id")) or 0
    original_title = _text(work, "original_title")
    original = _date(
        _text(work, "original_publication_year"),
        _text(work, "original_publication_month"),
        _text(work, "original_publication_day"),
    )

    return {
        "legacyId": legacy_id,
        "id": _text(book, "uri"),
        "title": title,
        "titlePrimary": title.split(":", 1)[0].strip(),
        "webUrl": _text(book, "url") or _text(book, "link") or f"https://www.goodreads.com/book/show/{legacy_id}",
        "imageUrl": "" if "nophoto" in image else image,
        "description": _text(book, "description"),
        "details": {
            "asin": _text(book, "kindle_asin") or _text(book, "asin"),
            "isbn13": _text(book, "isbn13"),
            "format": _text(book, "format"),
            "numPages": _int(_text(book, "num_pages")),
            "language": {"name": LANGUAGES.get(language, language)},
            "publisher": _text(book, "publisher"),
            "publicationTime": released,
        },
        "stats": {"averageRating": average, "ratingsCount": ratings, "ratingsSum": round(average * ratings)},
        "primaryContributorEdge": {"node": primary},
        "bookGenres": [],
        "bookSeries": series if series is not None else _series_works(book),
        "work": {
            "legacyId": work_id,
            "id": _text(work, "work_uri") or _text(work, "uri"),
            "details": {"webUrl": f"https://www.goodreads.com/work/{work_id}", "publicationTime": original or released},
            "bestBook": {
                "legacyId": _int(_text(work, "best_book_id")) or legacy_id,
                "title": original_title,
                "titlePrimary": original_title,
                "primaryContributorEdge": {"node": {"legacyId": primary["legacyId"]}},
            },
            "editions": {"edges": []},
        },
    }


def node_from_book_show(text: str) -> Optional[dict]:
    """The book node of a book/show response, or None if it isn't one."""
    root = _parse(text)
    book = root.find("book") if root is not None else None
    if book is None:
        return None
    return _node(book)


def parse_author_list(text: str) -> tuple[str, list[dict], int, int]:
    """An author/list page: the author's name, book nodes, and the last book's position of the total.

    Series come from series_by_work; author/list carries none.
    """
    root = _parse(text)
    author = root.find("author") if root is not None else None
    if author is None:
        raise ValueError("not an author/list response")

    books = author.find("books")
    nodes = [_node(b, series=[]) for b in (list(books) if books is not None else [])]
    end = _int(books.get("end", "0")) if books is not None else 0
    total = _int(books.get("total", "0")) if books is not None else 0
    return _text(author, "name"), nodes, end or 0, total or 0


# series/list answers with at most this many entries and has no further pages
SERIES_LIST_LIMIT = 300


def series_by_work(text: str) -> dict[int, list[dict]]:
    """An author's series/list as bookSeries entries by work id."""
    return parse_series_list(text)[0]


def parse_series_list(text: str) -> tuple[dict[int, list[dict]], bool]:
    """An author's series/list as bookSeries entries by work id, and whether it may be cut short."""
    root = _parse(text)
    entries = root.find("series_works") if root is not None else None
    if entries is None:
        raise ValueError("not a series/list response")

    series: dict[int, list[dict]] = {}
    for sw in list(entries):
        work_id = _int(_text(sw.find("work"), "id"))
        series_id = _text(sw.find("series"), "id")
        if work_id and series_id:
            series.setdefault(work_id, []).append(
                _series_entry(series_id, _text(sw.find("series"), "title"), _text(sw, "user_position"))
            )
    return series, len(list(entries)) >= SERIES_LIST_LIMIT


def parse_search(text: str) -> list[dict]:
    """A search/index response: one hit per work, its best book, with titles and names."""
    root = _parse(text)
    results = root.find("search/results") if root is not None else None
    if results is None:
        raise ValueError("not a search response")

    hits = []
    for work in list(results):
        book = work.find("best_book")
        author = book.find("author") if book is not None else None
        book_id = _int(_text(book, "id"))
        if not book_id:
            continue
        hits.append({
            "BookId": book_id,
            "WorkId": _int(_text(work, "id")) or 0,
            "AuthorId": _int(_text(author, "id")) or 0,
            "AuthorName": _text(author, "name"),
            "Title": _strip_series(_text(book, "title")),
        })
    return hits
