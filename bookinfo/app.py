from __future__ import annotations

import glob
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Response
from fastapi.responses import RedirectResponse

import google_books as gb_module
from goodreads import GoodreadsBlockedError, GoodreadsClient, GoodreadsDataError, _build_series, map_book, map_work

logger = logging.getLogger(__name__)

LOG_DIR = os.getenv("BOOKINFO_LOG_DIR", "/logs")
LOG_KEEP = int(os.getenv("BOOKINFO_LOG_KEEP", "10"))
GR_RATE = float(os.getenv("BOOKINFO_GR_RATE", "3"))
BATCH_SIZE = int(os.getenv("BOOKINFO_BATCH_SIZE", "20"))

PENDING_TTL = 2 * 3600  # 2 hours in seconds

goodreads_client: Optional[GoodreadsClient] = None
_pending_complete: dict[int, tuple[dict, float]] = {}
_background_in_progress: set[int] = set()
# Background completions that failed, by author, reported to the next request for that author
_failed_background: dict[int, str] = {}


def _setup_file_logging() -> None:
    """Write logs to a timestamped file in LOG_DIR, keeping the last LOG_KEEP files."""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
    except OSError:
        logger.warning("Could not create log directory %s, file logging disabled", LOG_DIR)
        return

    timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H-%M-%S")
    log_path = os.path.join(LOG_DIR, f"bookinfo-{timestamp}.log")

    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s|%(levelname)s|%(name)s|%(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    logging.getLogger().addHandler(handler)
    logger.info("Logging to %s", log_path)

    # Prune old log files beyond LOG_KEEP
    pattern = os.path.join(LOG_DIR, "bookinfo-*.log")
    old_files = sorted(glob.glob(pattern))
    for old in old_files[:-LOG_KEEP]:
        try:
            os.remove(old)
        except OSError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    _setup_file_logging()
    global goodreads_client
    goodreads_client = GoodreadsClient(rate=GR_RATE, batch_size=BATCH_SIZE)
    try:
        yield
    finally:
        await goodreads_client.close()


app = FastAPI(lifespan=lifespan)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _upstream_error(exc: Exception, context: str) -> HTTPException:
    """Translate an upstream Goodreads failure into a status Readarr can act on.

    Previously these propagated as opaque 500s (and /search swallowed them entirely and
    returned an empty list), so a revoked API key was indistinguishable from "no results".
    """
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 401:
            logger.error(
                "Goodreads rejected our API key (HTTP 401) while %s. The key has most likely "
                "been rotated - see rreading-glasses issue #586.",
                context,
            )
            return HTTPException(
                status_code=502,
                detail="Upstream rejected our API key (HTTP 401); it may have been rotated",
            )
        if status == 403:
            logger.error(
                "Goodreads returned HTTP 403 (WAFForbiddenException) while %s. This is AWS "
                "rate-limiting this IP, not a bad key; back off and retry later.",
                context,
            )
            return HTTPException(
                status_code=502,
                detail="Upstream blocked this instance (HTTP 403); likely rate limited",
            )
        logger.error("Goodreads returned HTTP %d while %s", status, context)
        return HTTPException(status_code=502, detail=f"Upstream returned HTTP {status}")

    if isinstance(exc, GoodreadsBlockedError):
        logger.warning("Goodreads is blocking %s requests while %s", exc.operation, context)
        minutes = max(1, round(exc.retry_in / 60))
        return HTTPException(
            status_code=502,
            detail=f"Goodreads is blocking {exc.operation} requests from this instance (WAFForbiddenException); "
            f"bookinfo will try again in about {minutes} minutes",
        )

    if isinstance(exc, GoodreadsDataError):
        logger.warning("Unusable answer from Goodreads while %s: %s", context, exc)
        return HTTPException(status_code=502, detail=str(exc))

    logger.exception("Unexpected upstream failure while %s", context)
    return HTTPException(status_code=502, detail=f"{type(exc).__name__}: {exc}")


@app.get("/author/changed")
async def author_changed():
    """Tell Readarr no global author changes are available (use its own schedule)."""
    return {"Limited": True, "Ids": []}


@app.get("/author/{author_id}")
async def get_author(author_id: int, background_tasks: BackgroundTasks, kca: str = Query(default="")):
    # Return any pending data (partial or complete). Only pop when Partial=False so
    # Readarr can poll and see incremental progress as each page is fetched.
    # A failed background completion is reported once: Readarr ends that refresh, keeping the
    # partial data without deleting anything, and the next refresh starts a fresh fetch.
    failure = _failed_background.pop(author_id, None)
    if failure:
        raise HTTPException(status_code=502, detail=f"Fetching the rest of author {author_id}'s books failed: {failure}")

    if author_id in _pending_complete:
        data, deadline = _pending_complete[author_id]
        if deadline < time.monotonic():
            _pending_complete.pop(author_id)
        else:
            if not data.get("Partial", False):
                _pending_complete.pop(author_id)
            return data

    try:
        # The profile gives the name, overview and death date, which tells Readarr the
        # author won't publish again. A refresh already has the kca, so it can do without.
        try:
            profile = await goodreads_client.author_profile(author_id)
        except Exception as exc:
            if not kca:
                raise
            logger.warning("Couldn't read author %d's profile: %s", author_id, exc)
            profile = {}

        partial, first_page_next_token = await goodreads_client.fetch_author_fast_path(
            author_id=author_id,
            author_name=profile.get("name") or "",
            author_kca=kca or profile.get("kca") or "",
            author_image_url=profile.get("image_url") or "",
            author_description=profile.get("about") or "",
        )
        partial["Born"] = profile.get("born")
        partial["Died"] = profile.get("died")
    except LookupError:
        raise HTTPException(status_code=404, detail=f"Author {author_id} not found in Goodreads")
    except Exception as exc:
        raise _upstream_error(exc, f"fetching author {author_id}") from exc

    # If name is still empty, extract it from contributor data in works GraphQL response.
    if not partial.get("Name"):
        for work in partial.get("Works", []):
            for book in work.get("Books", []):
                for contrib in book.get("Contributors", []):
                    if contrib.get("ForeignId") == author_id and contrib.get("Name"):
                        partial["Name"] = contrib["Name"]
                        break
                if partial.get("Name"):
                    break
            if partial.get("Name"):
                break

    async def _complete_and_store():
        if author_id in _background_in_progress:
            return
        _background_in_progress.add(author_id)

        def on_progress(works_by_id: dict, total_count: int = 0) -> None:
            """Called after each individual book — update _pending_complete with Partial=True."""
            intermediate = {
                **partial,
                "Works": list(works_by_id.values()),
                "Series": _build_series(works_by_id),
                "TotalBookCount": total_count or partial.get("TotalBookCount", 0),
                "Partial": True,
            }
            _pending_complete[author_id] = (intermediate, time.monotonic() + PENDING_TTL)

        try:
            complete = await goodreads_client.complete_author_background(
                author_id=author_id,
                partial_data=partial,
                kca=kca,
                first_page_next_token=first_page_next_token,
                google_supplement_fn=gb_module.supplement_ebook_edition,
                on_progress=on_progress,
            )
            complete["Partial"] = False
            now = time.monotonic()
            _pending_complete[author_id] = (complete, now + PENDING_TTL)
            # Evict stale entries
            stale = [aid for aid, (_data, deadline) in _pending_complete.items() if deadline < now]
            for aid in stale:
                _pending_complete.pop(aid, None)
        except Exception as exc:
            logger.warning("Background completion failed for author %d: %s", author_id, exc)
            _pending_complete.pop(author_id, None)
            _failed_background[author_id] = str(exc)
        finally:
            _background_in_progress.discard(author_id)

    if first_page_next_token:
        partial["Partial"] = True
        # Seed the cache immediately so subsequent polls are served from here
        # rather than triggering a fresh fast-path fetch each time.
        _pending_complete[author_id] = (partial, time.monotonic() + PENDING_TTL)
        background_tasks.add_task(_complete_and_store)
    else:
        partial["Partial"] = False

    return partial


@app.delete("/cache/author/{author_id}", status_code=204)
async def delete_author_cache(author_id: int):
    """Remove any pending completed data for this author."""
    _pending_complete.pop(author_id, None)
    _failed_background.pop(author_id, None)
    return Response(status_code=204)


@app.get("/work/{work_id}")
async def get_work(work_id: int, edition: Optional[int] = Query(default=None)):
    try:
        payload = await goodreads_client.get_work(work_id, edition)
    except Exception as exc:
        raise _upstream_error(exc, f"fetching work {work_id}") from exc
    if not payload:
        raise HTTPException(status_code=404, detail="Work not found")
    return payload


@app.get("/book/bulk")
async def get_book_bulk(id: list[int] = Query(default=[])):
    """Hydrate search results: resolve edition IDs to works via Goodreads."""
    if not id:
        return {"Works": [], "Series": [], "Authors": []}

    try:
        book_results = await goodreads_client.batch_graphql(id, for_search=True)
    except Exception as exc:
        raise _upstream_error(exc, "fetching books for a search") from exc

    works = []
    author_ids: set[int] = set()
    authors = []

    for gql_book in book_results:
        gql_work = gql_book.get("work") or {}
        work_foreign_id = gql_work.get("legacyId")
        if not work_foreign_id:
            continue
        contrib_edge = gql_book.get("primaryContributorEdge") or {}
        author_id = (contrib_edge.get("node") or {}).get("legacyId") or 0
        inline_editions = [
            e["node"]
            for e in (gql_work.get("editions") or {}).get("edges", [])
            if e and e.get("node")
        ]
        all_editions = [map_book(gql_book, author_id)] + [
            map_book(e, author_id) for e in inline_editions
        ]
        work_dict = map_work(gql_book, all_editions, author_id)
        works.append(work_dict)

        # Every author a work credits, so Readarr finds the one it files the work under
        for author in work_dict["Authors"]:
            if author["ForeignId"] and author["ForeignId"] not in author_ids:
                author_ids.add(author["ForeignId"])
                authors.append(author)

    return {"Works": works, "Series": [], "Authors": authors}


@app.post("/book/bulk")
async def post_book_bulk(ids: list[int]):
    """POST redirects to GET (compatibility)."""
    id_params = "&".join(f"id={i}" for i in ids)
    return RedirectResponse(url=f"/book/bulk?{id_params}", status_code=302)


@app.get("/book/{edition_id}")
async def get_book(edition_id: int):
    """Redirect to the author that has this edition."""
    try:
        book_results = await goodreads_client.batch_graphql([edition_id])
    except Exception as exc:
        raise _upstream_error(exc, f"fetching edition {edition_id}") from exc
    if book_results:
        contrib_edge = book_results[0].get("primaryContributorEdge") or {}
        author_id = (contrib_edge.get("node") or {}).get("legacyId")
        if author_id:
            return RedirectResponse(url=f"/author/{author_id}", status_code=302)

    raise HTTPException(status_code=404, detail="Edition not found")


@app.get("/series/{series_id}")
async def get_series(series_id: int):
    try:
        series = await goodreads_client.get_series(series_id)
    except Exception as exc:
        raise _upstream_error(exc, f"fetching series {series_id}") from exc
    if not series:
        raise HTTPException(status_code=404, detail="Series not found")
    return series


@app.get("/search")
async def search(q: str):
    try:
        return await goodreads_client.search(q)
    except Exception as exc:
        raise _upstream_error(exc, f"searching for {q!r}") from exc


@app.get("/recommended")
async def recommended():
    return {"WorkIds": []}
