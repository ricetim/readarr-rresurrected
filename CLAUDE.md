# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Status

Upstream Readarr was **retired** in early 2025 when its Goodreads metadata source became unusable.

This repository is an actively developed **fork** that keeps the codebase alive. The two main
divergences from upstream are:

1. **A self-hosted metadata service** (`bookinfo/`) replaces the dead Readarr cloud API.
2. **Native private-tracker indexers** (MyAnonamouse, Bibliotik) instead of Prowlarr-only access.

When reading upstream docs or old issues, assume anything about `api.bookinfo.club` or the
Readarr cloud metadata server is no longer true here.

## Architecture Overview

Readarr is an ebook/audiobook manager — a .NET 8 backend with a React/Redux frontend, modeled
after Sonarr/Radarr. This fork adds a Python metadata sidecar.

### Backend (`src/`)

The backend is split into these key assemblies (all loaded at startup via `Bootstrap.ASSEMBLIES`):

- **`NzbDrone.Core`** — All business logic: books, authors, download clients, indexers, metadata, media files, quality profiles, scheduler. The largest and most important project.
- **`Readarr.Api.V1`** — REST API controllers (ASP.NET Core). Each domain has its own subfolder mirroring `NzbDrone.Core`.
- **`Readarr.Http`** — HTTP middleware, auth, SignalR hub setup.
- **`NzbDrone.Host`** — Application bootstrap, DI container setup (DryIoc), startup/shutdown lifecycle.
- **`NzbDrone.Console`** — Entry point for the console executable.
- **`NzbDrone.Mono` / `NzbDrone.Windows`** — Platform-specific implementations (OS service, disk access).
- **`NzbDrone.SignalR`** — Real-time push notifications to the frontend.

**Important namespace quirk:** Despite the executable being `Readarr`, all C# namespaces are `NzbDrone.*` (original project name). This is intentional and set in `src/Directory.Build.props` via `RootNamespace`.

**Dependency injection:** DryIoc. Services are auto-discovered by convention (interfaces `IFoo` implemented by `Foo` in the same assembly).

**Data access:** Dapper ORM against SQLite (default) or PostgreSQL. Repositories inherit from `BasicRepository<TModel>`. Database migrations are sequential numbered files in `src/NzbDrone.Core/Datastore/Migration/` (currently through `046_bookfile_last_remote_search.cs`).

**Command/event bus:** `NzbDrone.Core.Messaging` — commands implement `IExecute<TCommand>`, events implement `IHandle<TEvent>`. This is the primary way services communicate.

### Metadata service (`bookinfo/`)

A standalone **FastAPI (Python 3.12)** app that serves the metadata contract the C# side expects.
It fetches from Goodreads' GraphQL and XML APIs (the query shapes are replicated from
`rreading-glasses`) and enriches results via Google Books.

- Entry point `bookinfo/app.py`; Goodreads client in `goodreads.py`; Google Books in `google_books.py`; edition classification/dedup in `models.py`.
- Listens on port **28202**.
- Routes: `/author/{id}`, `/author/changed`, `/work/{id}`, `/book/{edition_id}`, `/book/bulk` (GET + POST), `/series/{id}`, `/search`, `/recommended`, and `DELETE /cache/author/{id}`.
- Readarr identifies a book by its Goodreads **work** id, and Goodreads has no work-by-id query.
  `/work/{id}` builds the work from its best book, as every book Goodreads returns names it.
  The edition Readarr sends (`?edition=`, sent by adding a book, manual import and single-book
  refresh) leads to that best book. Without a usable edition, `/work` reads the best book from the
  work's public editions page, which Goodreads has challenged since 2026-12-14. A book is used only
  if its work is the one asked for: work and book ids share one numeric space, so an unchecked
  lookup returns an unrelated book.
- Long author fetches are paginated in the background. `/author/{id}` returns the works fetched
  so far with `"Partial": true`, and `RefreshAuthorService` polls it every few seconds until the
  payload is complete, giving up after 300s without new works. While data is partial, refreshes
  must not delete anything: an entity missing from a partial payload may simply not have arrived
  yet. `RefreshBookService` never deletes books, and `RefreshSeriesService` skips deletions while
  `Author.IsPartial` is set. A work from the XML API, Hardcover or Open Library carries only one
  or two of its editions, and says so with `"EditionsIncomplete": true` (`Book.EditionsIncomplete`,
  not stored). `RefreshBookService` then deletes none of the book's editions, and an edition it adds
  doesn't take over the monitor.
- Env vars: `GOOGLE_BOOKS_API_KEY`, `HARDCOVER_API_KEY`, `BOOKINFO_LOG_DIR`, `BOOKINFO_LOG_KEEP`, `BOOKINFO_GR_RATE` (Goodreads req/sec), `BOOKINFO_BATCH_SIZE`, `BOOKINFO_XML_RATE`, `BOOKINFO_BLOCK_COOLDOWN`, `BOOKINFO_CONTACT`.
- Since 2026-12-03 Goodreads' firewall blocks GraphQL book (and sometimes author) queries from
  non-browser clients (`WAFForbiddenException`, often in a 200 body). `getSearchSuggestions`
  still passes, but `searchResults` (the author-name search fallback) is blocked. Lookups
  fall back in order: GraphQL, then Goodreads' XML API (`goodreads_xml.py`: book/show,
  author/list, series/list, search/index; same Goodreads ids), then Hardcover (`hardcover.py`,
  with `HARDCOVER_API_KEY`), then Open Library (`open_library.py`). Hardcover and Open Library
  have no Goodreads work, author or series ids, so they serve only search results, using the
  ids, series and author portraits the search gave (`_search_hints`, `_portraits`), and never
  authors. A search's results (`/book/bulk`, `for_search`) ask Hardcover first, in one request,
  because book/show takes 2–3 seconds a book. The XML API then fills in what Hardcover lacks,
  plus up to `PORTRAIT_LOOKUPS` authors' portraits. Its requests overlap, and the rate limiter
  spaces only their starts. Every other caller asks the XML API first, because those books go
  into the library. Every source is turned into GraphQL-shaped nodes so `map_book`/`map_work`
  serve them all. Don't send a browser User-Agent to get past the block.
- Since 2026-12-14 Goodreads also answers some of its page URLs (`/author/list/{id}`,
  `/author/show/{id}`, `/work/editions/{id}`) with a firewall challenge: HTTP 202, an empty body
  and `x-amzn-waf-action: challenge`. The XML API is called only in its `.xml` URL form (`/author/list/{id}.xml`),
  which still answers. A challenge blocks that endpoint for the block cooldown (`_is_waf_challenge`,
  `_xml_endpoint`). If Goodreads challenges the `.xml` URLs too, the XML API is closed to bookinfo.
  Never look for another URL that still answers, and never make bookinfo look like a browser.

**How the C# side reaches it:** `src/NzbDrone.Core/MetadataSource/MetadataRequestBuilder.cs` reads
the `READARR_METADATA_URL` env var, defaulting to `http://localhost:28202/{route}`. There is **no
database setting for this** — the old `MetadataSource` config row was removed. To point at a
different server (e.g. a separate `rreading-glasses` instance), set the env var before launching.

The consuming C# code lives in `src/NzbDrone.Core/MetadataSource/BookInfo/` (`BookInfoProxy`,
`BookInfoCacheService`, and the `BookInfoResource/` DTOs). The legacy `Goodreads/` and
`GoodreadsSearchProxy/` folders remain but are not the live path.

### Frontend (`frontend/`)

React 17 + Redux + React Router 5. The codebase is in a mixed JS→TypeScript migration: newer components use `.tsx`, older ones are `.js`. Both coexist under the same webpack build.

State management follows a consistent pattern:
- `frontend/src/Store/Actions/` — Redux action creators (one file per domain)
- `frontend/src/Store/Selectors/` — Reselect selectors
- Page-level components live in domain folders (`Author/`, `Book/`, `Settings/`, etc.)

CSS uses PostCSS with CSS Modules (`.css` files colocated with components).

## Commands

### Backend

```bash
# First-time setup (restore NuGet packages)
dotnet restore src/Readarr.sln

# Build backend (MUST build from solution, not individual project — SolutionDir needed for stylecop.json)
dotnet build src/Readarr.sln -p:Configuration=Debug -p:Platform=Posix --no-restore

# Build everything (backend + frontend + lint) for release
./build.sh

# Run a specific test class (build from solution first, then --no-build to avoid SA1200 errors)
dotnet build src/Readarr.sln -p:Configuration=Debug -p:Platform=Posix --no-restore && \
dotnet test src/NzbDrone.Core.Test/Readarr.Core.Test.csproj \
  --filter "FullyQualifiedName~SomeTestClass" \
  -p:Platform=Posix --no-build

# Run backend unit tests (Linux) — requires built _tests/ packages from build.sh
./test.sh Linux Unit Test

# Run backend integration tests (Linux)
./test.sh Linux Integration Test
```

### Frontend

```bash
# Install dependencies
yarn install

# Build frontend (outputs to _output/UI)
yarn build

# Watch mode for development
yarn start

# Lint JS/TS
yarn lint
yarn lint-fix

# Lint CSS
yarn stylelint-linux
```

### Metadata service

```bash
pip install -r bookinfo/requirements.txt

# Run tests (pytest.ini sets asyncio_mode=auto and pythonpath=.)
cd bookinfo && pytest

# Run locally — Readarr will find it on the default port
cd bookinfo && uvicorn app:app --host 127.0.0.1 --port 28202
```

Tests use `respx` to mock the Goodreads/Google Books HTTP calls — never hit the live APIs in tests.

### Docker

The `Dockerfile` is a three-stage build (node → dotnet SDK → Alpine runtime) that packages the
frontend, the .NET backend, and the Python `bookinfo` app into a **single container**.
`docker/supervisord.conf` runs both processes: `bookinfo` first (priority 10), then `Readarr`
(priority 20). Config volume is `/config`; the app listens on 8787.

```bash
docker compose up -d --build
```

## Code Style

**C#:** StyleCop enforced at build time. 4-space indentation, `using` directives outside namespace, `system` usings first. Warnings are treated as errors — the build will fail on style violations.

**Frontend JS:** ESLint with Prettier. 2-space indentation, single quotes, semicolons required. File names must match the exported name (`filenames/match-exported`). Import order is enforced (`simple-import-sort`).

**Frontend TypeScript:** Same ESLint config with `@typescript-eslint` rules added. Prettier is required for `.ts`/`.tsx` files.

**Python (`bookinfo/`):** `from __future__ import annotations` at the top, type hints throughout, module-level `logger = logging.getLogger(__name__)`.

## Key Patterns

**Adding a new API endpoint:** Create a controller in `src/Readarr.Api.V1/<Domain>/`, inherit from the appropriate base class. Mirror the resource model from `NzbDrone.Core`.

**Adding a command:** Create a `Command` subclass and an `IExecute<YourCommand>` implementation in `NzbDrone.Core`. DI picks it up automatically.

**Database schema changes:** Add a new migration file in `src/NzbDrone.Core/Datastore/Migration/` following the sequential numbering pattern (e.g., `046_your_change.cs`). Every mapped model
property needs a column: `SchemaVerifierFixture` migrates a fresh database and fails if any are
missing, and the same check runs at startup (`SchemaVerifier`, surfaced by `DatabaseSchemaCheck`).
Other Readarr forks reuse migration numbers for different changes, so a database brought over
from one can be marked as migrated while missing columns; never assume `VersionInfo` reflects
the schema.

**Official builds and telemetry:** `RuntimeInfo.IsProduction` comes from `BuildInfo.IsOfficialBuild`,
which is set only when the build passes `-p:ReadarrOfficialBuild=true` (the Dockerfile does). Upstream
inferred it from the version number, which made every 10.x+ release a "development" build: HTTP
redirects were not followed and Sentry reporting ignored the analytics setting. There is no
telemetry: Sentry and analytics were removed, because their endpoints belong to the original
Readarr project. Don't reintroduce `sentry.servarr.com`, piwik or similar endpoints.

**Server notifications:** `.github/server-notifications.json` is published by `pages.yml` as
`v1/notification`, which every install fetches at start and every 2 hours, showing each entry as a
health check in System → Status. Keep it `[]` unless there's something every user must see; entries
look like `{"type": "warning", "message": "...", "wikiUrl": "https://..."}`.
`ServerSideNotificationServiceFixture` fails if the file stops parsing.

**LazyLoaded properties:** Many model properties use `LazyLoaded<T>` — these are populated on-demand by the repository layer and should not be assumed to be populated unless explicitly queried.

**Adding a native indexer:** Follow the five-file convention used by `Indexers/MyAnonamouse/` and
`Indexers/Bibliotik/`:

| File | Role |
| --- | --- |
| `X.cs` | `HttpIndexerBase<XSettings>` subclass; declares `Name`, `Protocol`, `SupportsRss`, `SupportsSearch`, `PageSize`; wires up the generator and parser |
| `XRequestGenerator.cs` | `IIndexerRequestGenerator` — builds RSS and per-search-criteria requests |
| `XParser.cs` | `IParseIndexerResponse` — maps the tracker's response into `ReleaseInfo` |
| `XSettings.cs` | `IIndexerSettings` with `FluentValidation` rules; surfaces UI fields |
| `XInfo.cs` | Response DTOs for JSON deserialization |

Two hard-won gotchas when writing parsers for these trackers:

- **Titles must contain the author.** `DownloadDecisionMaker` runs
  `ParseBookTitleWithSearchCriteria()`, which fuzzy-matches the author against the title string.
  Trackers that return bare book titles will produce `foundAuthor == null` and every release gets
  rejected as "Unable to parse release". Format the title as `"Author - Book Title"` in the parser.
- **Don't reuse `BookQuery.GetQueryTitle()` for JSON bodies.** It URL-encodes spaces to `+` for
  Newznab query params. For JSON POST bodies use the raw value, e.g.
  `BookTitle.SplitBookTitle(Author.Name).Item1`.
- **But strip punctuation yourself when you bypass it.** `GetQueryTitle()` also removes every
  non-word character, and skipping it means raw title punctuation reaches the tracker. MAM parses
  its `text` field as a boolean query, where `!` is NOT and errors outright, and `?` and `-`
  silently match nothing — "Whose Body?" found no releases despite one being titled exactly that.
  Keep letters, digits, whitespace and apostrophes; replace the rest with a space.

Tests for indexers live in `src/NzbDrone.Core.Test/IndexerTests/<Name>Tests/`, with JSON/HTML
fixtures under `src/NzbDrone.Core.Test/Files/Indexers/<Name>/`.

## Scratch and Design Notes

- `docs/*.md` — **user documentation**, read on GitHub: `health-checks.md`, `settings.md`,
  `supported.md`, `troubleshooting.md`. The app links to their headings through `DocsUrls`
  (`src/NzbDrone.Core/Docs/DocsUrls.cs`) and `getDocsUrl` (`frontend/src/Utilities/getDocsUrl.js`);
  health checks link by their `#fragment`, integrations by their display name. After renaming a
  heading, a health check fragment or an integration, run
  `python3 .github/scripts/check_docs_anchors.py`, which fails on any link without a heading.
- `docs/plans/`, `docs/superpowers/` — developers' design docs and dated implementation plans.
- `.dev/` — untracked working notes, captured tracker API pages, and cache/webhook design drafts. Useful background, but treat as scratch rather than spec.
