# Changelog

**readarr-rresurrected** is a working fork of [Readarr](https://github.com/Readarr/Readarr),
the ebook and audiobook manager that the Servarr team retired in early 2025 when its metadata
source became unusable. The application itself was sound — only the data pipeline behind it had
failed — so this fork replaces that pipeline with a self-hosted metadata service bundled into
the same container, and adds native support for private trackers. Existing Readarr databases
migrate in place.

All notable changes to the fork are recorded here.

> **This file is the source of the in-app release notes.** On release, CI converts it into
> the update feed published to GitHub Pages, which Readarr reads to show "What's New" in
> System → Updates and in the modal after an update.
>
> Keep the format:
> - One `## [version] - YYYY-MM-DD` heading per release, newest first.
> - Only two subsection headings: `### New` and `### Fixed`. These map directly onto the two
>   buckets Readarr renders — anything else is dropped by the parser.
> - One bullet per entry, written for users rather than as a commit subject.

## [Unreleased]

### New

### Fixed

## [11.3.9] - 2026-12-17

### Fixed

- **Adding books and refreshing authors work again (#20).** Since 2026-12-14 Goodreads answers some
  of its pages with a check only a browser can pass. That broke author refreshes and adding books
  with "HTTP 202 without editions" or "without XML". `bookinfo` now:
  - reads an author's books through Goodreads' API, which still answers;
  - finds a book from the edition you picked instead of from the work's editions page;
  - looks up a single book you refresh by its monitored edition.

  A `work:` search, which names no edition, still can't be answered while Goodreads checks
  that page. A page Goodreads checks is left alone for 15 minutes instead of being asked again by
  every refresh.
- **Refreshing an author no longer deletes a book's other editions.** Goodreads' older API, used
  since 11.3.5, lists one edition per book. When it answered, an author refresh deleted every other
  edition of the book that wasn't monitored, added by hand or holding files. Editions missing from
  such an answer are now kept, and it can't change which edition is monitored. Editions already
  removed return once Goodreads lists a book's editions in full again.

## [11.3.8] - 2026-12-07

### Fixed

- **Searches are fast again.** Since Goodreads started blocking its newer API, `bookinfo` filled in
  each search result from Goodreads' older API, one book at a time at two to three seconds a
  book, so a search for five books took 15 to 25 seconds. With a `HARDCOVER_API_KEY`, a search's
  results now come from Hardcover in a single request, with authors' portraits from Goodreads'
  search, and a search for "Neal Bascomb" takes about a second. Books Hardcover doesn't have, and
  every search without a key, still use Goodreads' older API, but its requests now run side by
  side, about twice as fast.

## [11.3.7] - 2026-12-07

### Fixed

- **Search results show authors' portraits.** An author not yet in your library appeared without a
  picture: the author details `bookinfo` sent with search results had no image, though Goodreads
  has one.

## [11.3.6] - 2026-12-07

### Fixed

- **A search no longer fails because Goodreads errors on one of its results.** Goodreads' older API,
  which 11.3.5 falls back to, sometimes answers a book with an error, and that failed the whole
  search with "Upstream returned HTTP 503". The other results are now shown, and the failing book is
  looked up on Hardcover (with `HARDCOVER_API_KEY`) or Open Library instead.

## [11.3.5] - 2026-12-07

### New

- **Books and authors keep working while Goodreads blocks its main API.** Since 3 December,
  Goodreads rejects the book and author lookups this fork relies on, so searches failed with
  "Unable to communicate with ReadarrAPI" and author refreshes stopped. `bookinfo` now falls back
  to Goodreads' older XML API, which still answers with the same Goodreads ids, so nothing in your
  library changes: searches, adding books and author refreshes go through it. Books looked up this
  way come with one edition each, and books from an author's list mostly without a language, which
  the default metadata profile accepts; a profile that excludes unknown languages will skip them.
- **Hardcover and Open Library as last resorts for search results.** When neither Goodreads API
  has a book from a search, `bookinfo` looks it up on Hardcover, if you set `HARDCOVER_API_KEY`
  (create one in your Hardcover account settings), and then on Open Library. Authors are never
  refreshed from them, as they don't know your library's Goodreads ids.
- **Authors who have died are marked Ended,** from the date of death on their Goodreads profile, and
  their details are refreshed monthly instead of weekly.

### Fixed

- **Readarr sends Goodreads far fewer requests.** Every author counted as still writing and was
  refreshed every 2 days, and once lookups failed, every author every day: about 290 authors and
  thousands of requests in a burst each noon in one library, enough to get it rate-limited.
  Authors are now refreshed weekly, an author without a book in 25 years monthly, and after
  Goodreads blocks a kind of request `bookinfo` stops sending it for 15 minutes
  (`BOOKINFO_BLOCK_COOLDOWN`).
- **A file Readarr couldn't identify is no longer searched for again after every refresh** while
  lookups are failing; a failed search is retried after a day.
- **Search and refresh errors say what went wrong,** such as Goodreads blocking lookups, instead of
  "Unable to communicate with ReadarrAPI, returning status code: InternalServerError".

## [11.3.4] - 2026-10-31

### Fixed

- **Refreshing an author no longer stops partway, or moves books to other authors.** Since 11.3.2,
  a book that Goodreads credits to a co-author or a different author could make every refresh of
  its author fail after that book, or add the other author to your library and move the book and
  its files there. Books now stay with the author you have them under, and one book Goodreads can't
  be reached for no longer ends the refresh.
- **Refreshing keeps the edition you picked, and the files you imported.** A refresh deleted any
  edition Goodreads didn't list for the book, which, with one edition kept per format and language,
  was often the one you chose, monitored or imported a file as. That file was then shown as missing.
- **Adding a book keeps the edition you or your import list picked.** 11.3.3 could add the most
  popular edition instead, possibly in another language. A book whose chosen edition Goodreads
  doesn't list for it is now refused with a message saying so.
- **Co-authored books can be added from search,** where adding a book such as Good Omens failed with
  "Object reference not set to an instance of an object". Import lists add them too, and when the
  book goes under a co-author the list didn't name, that author is added monitoring only that book.
- **Authors you have had for a while are no longer deleted when Goodreads can't find them.** A
  refresh removed an author with no files whenever the metadata service answered "not found", which
  Goodreads also does for authors it still has. A newly added author that isn't found is still
  removed.
- **Authors keep their overview and name through refreshes.** Every refresh cleared the author's
  overview, and since 11.3.3 an author whose books Goodreads couldn't return lost their name, which
  stops releases from matching.
- **Authors and books whose first refresh failed are refreshed again on schedule.**
- **Authors with many books no longer stay partly loaded after Goodreads blocks a request.** Once
  fetching the rest of an author's books failed, only the books fetched so far were ever offered,
  every refresh of the author waited five minutes for more, and the rest arrived only after a
  restart.
- **Manually importing a file as an edition not yet in your library works,** instead of failing the
  import, and looks the edition up once rather than once per file.
- **Goodreads blocking requests is reported as an error, not as "A book with this ID was not
  found",** and Refresh Book shows when the metadata service fails.
- **Import lists:** one item that can't be looked up no longer stops the rest of the list, and a
  sync stops after three failures in a row instead of waiting on each item while the metadata
  service is down.
- **Covers are only decoded as JPEG, PNG, WebP or GIF,** which keeps a newly published flaw in the
  image library's TIFF decoder out of reach.

## [11.3.3] - 2026-10-31

### Fixed

- **One book Goodreads can't find no longer breaks a search or an author.** A search failed with
  "Unable to communicate with ReadarrAPI, returning status code: InternalServerError" when any of
  its results was missing from Goodreads, and adding an author could fail with "Author not found"
  for the same reason. The books that were found are now shown. Thanks to @thejko
  ([#19](https://github.com/ricetim/readarr-rresurrected/issues/19)).

## [11.3.2] - 2026-10-30

### Fixed

- **Books can be added from search again.** Opening or adding a single book from a search
  failed with "A book with this ID was not found" for every book, because the bundled metadata
  service couldn't look up a book on its own. Adding a whole author was not affected. Thanks to
  @bknoodles ([#15](https://github.com/ricetim/readarr-rresurrected/pull/15)).
- **Searches that find two editions of the same book show results.** Such a search, "Project
  Hail Mary" among them, came back empty, and the log showed "An item with the same key has
  already been added" ([#14](https://github.com/ricetim/readarr-rresurrected/issues/14)).
- **Docker images report themselves as Docker installs.** System → Status showed no package
  version or author and an update method of built-in, because the image wrote its package
  details where Readarr doesn't look. Thanks to @lusoris ([#17](https://github.com/ricetim/readarr-rresurrected/pull/17)).
- **Refreshing an author no longer fails on a book with no monitored edition** while
  downloading covers. Thanks to @icco ([#18](https://github.com/ricetim/readarr-rresurrected/pull/18)).

## [11.3.1] - 2026-10-13

### New

- **Rescans stop searching Goodreads again for files they can't identify.** Every rescan used to
  search for each unidentified file in your library again, adding to the requests that get
  Goodreads to block you. A search that finds nothing is now remembered for 30 days, or until the
  file changes. Such files are still matched against the books already in your library, and
  downloads and manual imports always search. Based on [Bookshelf #183](https://github.com/pennydreadful/bookshelf/pull/183).

### Fixed

- **Update All on the author index refreshes your authors.** Unless authors were selected in the
  editor, it refreshed none of them.
- **Goodreads Series import lists import the whole series.** They stopped after the first 100
  works: Nancy Drew Mystery Stories has 175, The Hardy Boys 238. From [Bookshelf #151](https://github.com/pennydreadful/bookshelf/pull/151).
- **Books sent to Calibre get the right language.** Calibre before 9.14 read the language Readarr
  sent one letter at a time, so every book was tagged with the language "E". Books already
  affected are corrected the next time Readarr updates them in Calibre. Reported in
  [Bookshelf #119](https://github.com/pennydreadful/bookshelf/pull/119).
- **Metadata servers that send empty lists as `null` work.** rreading-glasses, among others, does
  this, so with `READARR_METADATA_URL` pointing at one, adding or refreshing some authors failed and
  some searches returned nothing. From [Bookshelf #85](https://github.com/pennydreadful/bookshelf/pull/85), [#93](https://github.com/pennydreadful/bookshelf/pull/93) and [#111](https://github.com/pennydreadful/bookshelf/pull/111).
- **Refreshing a book that has been removed from Goodreads no longer fails**, and no longer stops a
  refresh of several books partway through.
- **Retagging an audiobook no longer fails** when its tags hold only an original year and the book
  has no release date. From [Bookshelf #161](https://github.com/pennydreadful/bookshelf/pull/161).
- **The column headers of a book's file list line up with the columns.** Each header sat one
  column to the right of its values. From [Bookshelf #86](https://github.com/pennydreadful/bookshelf/pull/86).
- **Passwords and API keys are hidden in the container's log output** (`docker logs`), as they
  already were in Readarr's log files. Builds on [Bookshelf #149](https://github.com/pennydreadful/bookshelf/pull/149).

## [11.3.0] - 2026-10-13

### New

- **Readarr now runs on .NET 8.** .NET 6 reached end of support in November 2024 and no longer
  receives security fixes. The Docker image bundles the .NET 8 runtime, so there's nothing to
  install. Your library, settings, API key and login carry over: you stay signed in across the
  upgrade.

### Fixed

- **Email notifications use an up-to-date mail library.** The email notification's MailKit and
  MimeKit libraries are updated to 4.16, which fixes published security vulnerabilities.

## [11.2.5] - 2026-10-12

### Fixed

- **Series keep their books after an author refresh.** Refreshing an author could save the links
  between a series and its books without the book's database ID. On PostgreSQL the refresh failed
  with a `FK_SeriesBookLink_BookId_Books_Id` error; on SQLite, the default, the broken links were
  saved silently, so series could show missing books. Links are now resolved against the books in
  your library, and the next complete refresh of an author replaces any broken ones. Fixed by
  [@icco](https://github.com/icco) in [#13](https://github.com/ricetim/readarr-rresurrected/pull/13).

## [11.2.4] - 2026-10-10

### New

- **Support this project on Ko-fi.** The heart in the header and **System → Status →
  Donations** linked to the Open Collective pages of the original Readarr, which is retired, and
  its sibling projects. They now link to this project's
  [Ko-fi page](https://ko-fi.com/timothyrice). Donating is entirely optional; nothing in Readarr
  asks or changes either way.

- **Documentation for this project.** The "more info" links on health checks, integrations and
  settings opened the original Readarr wiki, which describes a different project and knows nothing
  of this fork's own features. They now open documentation written for this project, covering
  every health check, every integration (including MyAnonamouse and Bibliotik), troubleshooting,
  and the settings that need explaining. It lives in the
  [docs folder](https://github.com/ricetim/readarr-rresurrected/tree/develop/docs) of the
  repository.

### Fixed

- **The Metadata Source setting is removed** from Settings → Development. It hadn't done anything
  since the metadata server moved into the container. To use a different server, set the
  `READARR_METADATA_URL` environment variable instead.
- **Help and support links now point to this project.** System → Status → More Info linked to
  the original Readarr's website, wiki, Reddit and Discord, and to its archived issue tracker,
  where bug reports go unread. It now links to this project's GitHub page, issues and releases.
- **Goodreads Bookshelves and Owned Books are removed,** both the import lists and the
  notifications. They signed in to Goodreads through the original Readarr project's
  authentication service, so your Goodreads credentials passed through a server this project
  doesn't control, for an API Goodreads closed to new developers in 2020. Any you had set up are
  removed automatically on the next start. Goodreads List and Goodreads Series imports remain.
- **No more "Failed to retrieve server notifications" error** in the log at every start.
- **A few warnings no longer appear twice in the log,** a side effect of removing error
  reporting in 11.2.3.

## [11.2.3] - 2026-10-10

### Fixed

- **No more error reports sent to the original Readarr project.** Every release since 10.0
  sent error reports (error messages and stack traces) to the original Readarr project's error
  tracking service at sentry.servarr.com, and loaded that service's error reporting into the web
  interface, even with **Send Anonymous Usage Data** turned off. The cause was a check inherited
  from the original Readarr, which decided whether a build was a release from its version number,
  and treated every version from 10.0 up as a developer's test build, where reporting is always
  on. This project has never run that service or received any of that data. Both forms of
  reporting are now removed entirely, along with the setting, which no longer did anything.
- **Indexers that redirect downloads work again.** The same check made Readarr refuse to follow
  HTTP redirects, so indexers whose downloads redirect, such as NZBs.in with Prowlarr's
  **Redirect** option (which its documentation requires), failed with "Root element is missing"
  before the NZB reached the download client. Release images are now marked as releases when
  they're built, so redirects are followed again. A side effect: your browser can cache the web
  interface again, so pages load faster. Reported by [@tucker19](https://github.com/tucker19)
  in [#12](https://github.com/ricetim/readarr-rresurrected/issues/12).

## [11.2.2] - 2026-10-08

### Fixed

- **Refreshing a large author no longer churns or stalls.** While a big author's books were
  still loading, each update listed only the first page's series, so Readarr removed and re-added
  series as the pages arrived. Every update now carries all the series seen so far. Without a
  Google Books API key, the metadata service also spent a long stretch on lookups that couldn't
  succeed, long enough for Readarr to give up on the refresh; those lookups are now skipped when
  no key is set. The unused `READARR_URL` and `READARR_API_KEY` settings are gone too; they have
  done nothing since the metadata service stopped calling back into Readarr. Fixed by
  [@bknoodles](https://github.com/bknoodles) in
  [#4](https://github.com/ricetim/readarr-rresurrected/pull/4).

- **Authors no longer fail to load because of one bad publication date.** If any edition
  carried a malformed date from Goodreads, such as one landing in the year 20221, the whole
  author failed to load. That date is now ignored and the rest of the author loads normally.
  Fixed by [@ZiIlaGit104](https://github.com/ZiIlaGit104) in
  [#8](https://github.com/ricetim/readarr-rresurrected/pull/8).

## [11.2.1] - 2026-10-08

### New

- **Docker images for arm64.** Every image is now published for `linux/arm64` as well as
  `linux/amd64`, so Readarr runs on 64-bit Raspberry Pi OS, other arm64 boards and servers, and
  Apple Silicon without building it yourself. Docker picks the right one automatically, and the
  tags are unchanged. Requested by [@tlaziuk](https://github.com/tlaziuk); the groundwork,
  including testing on a Raspberry Pi 5, was done by [@ZiIlaGit104](https://github.com/ZiIlaGit104)
  in [#9](https://github.com/ricetim/readarr-rresurrected/pull/9).

## [11.2.0] - 2026-10-08

### New

- **Readarr now checks its database at startup for missing columns.** A database upgraded by a
  different Readarr fork can say it is fully up to date while missing parts that this fork's
  pages and searches rely on, and until now that only showed up later as confusing errors.
  Readarr now compares the database with what it expects each time it starts, and names any
  missing columns in System → Status and in the log. It reports the problem but doesn't try to
  repair it, because the skipped upgrade may have done more than add a column.

### Fixed

- **Refreshing an author no longer deletes most of its series.** Readarr fetches a large
  author's books in pages, and treated each page as the complete list, deleting any series it
  didn't mention yet. Series normally came back once the last page arrived, but a refresh that
  stopped early (Readarr gives up after five minutes without progress) left them deleted, and
  libraries lost series day by day. Series and their book links are now only removed once the
  full list has arrived, the same rule books already followed. Lost series return on the next
  complete refresh. Reported with measurements in
  [#4](https://github.com/ricetim/readarr-rresurrected/pull/4) by
  [@bknoodles](https://github.com/bknoodles).

## [11.1.4] - 2026-10-08

### Fixed

- **Books whose titles differ only by subtitle no longer collide.** Titles were cut off at the
  colon, so "Magnolia Parks", "Magnolia Parks: The Long Way Home" and "Magnolia Parks: Into the
  Dark" all became "Magnolia Parks". Their files resolved to the same folder, so the second
  import failed with "destination already exists", and releases could be matched to the wrong
  book. Books now keep their full title, and the `{Book Subtitle}` naming token, which was always
  empty, now works. **Heads-up:** after the next refresh, any book with a subtitle is renamed in
  Readarr. If your book naming uses `{Book Title}`, new files for those books go into a folder
  that includes the subtitle, and a rename preview will offer to move existing ones. To keep the
  short names, use `{Book TitleNoSub}` instead. Reported by
  [@12999mike](https://github.com/12999mike).

## [11.1.3] - 2026-09-29

### Fixed

- **Databases brought over from the Faustvii fork can add authors again.** Adding an author
  failed outright, because a column this fork introduced was never created. The two forks number
  their database upgrades identically up to a point and then diverge, using the same number for
  different changes, so the upgrade that adds the column was recorded as already done and
  skipped. It is now applied again under a new number, and does nothing on installations that
  already have it. Databases coming from upstream Readarr were never affected.
  Reported by [@goodboyrobot](https://github.com/goodboyrobot).

## [11.1.2] - 2026-09-17

### Fixed

- **Searching MyAnonamouse for a title containing punctuation now returns results.** The tracker
  reads its search box as a boolean query rather than as plain text, so a question mark or a
  hyphen in a title quietly matched nothing and an exclamation mark failed outright. Searching
  for "Whose Body?" found no releases at all, even though the tracker holds one titled exactly
  that. Punctuation is now removed from the search text before the request is sent, keeping
  apostrophes, which match either way.

## [11.1.1] - 2026-09-11

### Fixed

- **Hardlinks are now used when importing a folder by hand.** The setting was only consulted
  when a download client was attached to the import, so importing a path from the interface
  moved the files instead of linking them. For a torrent that was still seeding, that took its
  data away. Importing with the explicit Move option still moves, since that is a direct
  instruction to consume the source.

## [11.1.0] - 2026-09-11

### New

- **Ebooks and audiobooks are now ranked and cut off separately.** A quality profile used to
  hold one ordered list of formats and a single cutoff covering both kinds of book, which meant
  an audiobook always outranked an ebook and satisfied the cutoff on its own. Each profile now
  has its own cutoff for ebooks and for audiobooks, set under Settings, Profiles. The format
  ordering you already drag to arrange is the preference ranking, and it is now read separately
  for each kind. Existing profiles are converted on upgrade: your current cutoff keeps its
  meaning for the kind of book it named, and the other kind takes the best format the profile
  already allows.
- **A book can hold one ebook and one audiobook at the same time.** The two no longer compete.
  Within each kind a single file is kept, and a format ranked higher in the profile replaces the
  one on disk, so a preferred EPUB takes over from a PDF while the audiobook is left alone.
  A profile that allows no formats of one kind simply never wants that kind, so nothing starts
  downloading until you allow it.

### Fixed

- **Importing an ebook no longer deletes the audiobook, and the other way round.** Importing any
  file for a book removed every file already held for it, so downloading an ebook destroyed an
  audiobook that was already in the library, and the next audiobook import destroyed the ebook.
- **Ebooks are no longer refused while an audiobook is on disk.** Audiobook formats sit above
  ebook formats in the default ranking, so an ebook was judged against the audiobook and turned
  away both when searching and when importing. A PDF was refused the same way whenever an EPUB
  was present.

## [11.0.4] - 2026-09-10

### Fixed

- **Multi-file audiobooks now import every file.** An audiobook split across many audio files
  imported only its first file once the download finished, while importing the same files by
  hand worked. Every part was being given the same destination filename, so each file after the
  first was refused because that name was already taken. Importing by hand set the part count
  itself, which is why only automatic import was affected.
- **Audiobook parts whose tags carry no track number are numbered by filename.** Files without a
  usable track number in their tags were all treated as the same part of the book and quietly
  discarded down to one. Parts are now numbered in filename order whenever the tags do not tell
  them apart, which also covers multi-disc rips that restart numbering on each disc.

## [11.0.3] - 2026-09-08

### Fixed

- **Author search works again for names the suggestion endpoint cannot resolve.** Goodreads
  versioned a type in their search schema, which made the author-name fallback query invalid,
  so those searches failed outright instead of returning results. The fallback is now also
  best-effort: if that schema changes again, an affected search returns no results rather than
  reporting search as broken. Reported by [@kyleslaw88](https://github.com/kyleslaw88).
- **Goodreads list imports no longer abort when an author has no slug.** A shelf import can
  supply only a foreign ID and a name; those authors were saved with an empty title slug, which
  violates a database constraint and aborted the entire sync. Minimum metadata is now filled in
  at add time, with the full record still populated by the refresh that follows.
  Thanks to [@FrankGasparovic](https://github.com/FrankGasparovic) for diagnosing and fixing this.
- **A test that expired on 13 July 2026 no longer fails permanently.** The malformed-cookie test
  hardcoded a future date that has since passed; it is now generated relative to the current
  date so it cannot expire again.
- **Fewer database lock errors on large libraries.** Bulk updates now run in a single
  transaction instead of committing row by row, and SQLite waits longer for a busy lock before
  giving up. Refreshes on big libraries are faster and less likely to fail part-way.

## [11.0.2] - 2026-09-06

### New

- **qBittorrent API key support.** qBittorrent 5.1 and later can issue an API key; set it under
  the download client's advanced settings to use it instead of a username and password.

### Fixed

- **qBittorrent logins no longer fail against newer versions.** Recent qBittorrent releases answer
  a successful login with an empty response, which was treated as a failure.
- **qBittorrent behind a reverse proxy that does its own authentication** no longer has empty
  credentials sent on every request.
- **One unreachable service no longer stops every health check from running.** The system time
  check contacted an endpoint that retired with upstream Readarr; when it failed, the exception
  aborted the whole run, so unrelated checks silently stopped reporting. It now fails on its own
  and verifies the clock against the server date returned with the update feed.

## [11.0.1] - 2026-09-06

### New

- **Basic authentication has been removed.** It sent your credentials on every request and had
  no way to log out; Forms authentication does the same job with a proper login page and a
  session. Anyone using Basic is switched to Forms automatically on first start, keeping the
  same username and password — no action needed.

## [11.0.0] - 2026-09-06

Major version bump: this release changes the database schema twice, removes release-group
handling throughout, and adds two significant indexer capabilities.

### New

- **Release details in interactive search.** Each MyAnonamouse result can be expanded to show
  narrator, file count, series, category, tags, and the full description, so you can tell
  editions apart without opening the tracker. Releases from other indexers are unchanged.
- **Bibliotik is now a native indexer.** Cookie-based authentication, no Prowlarr required.
- **Language filtering.** MyAnonamouse language is parsed onto every release, shown as a column
  in interactive search, and quality profiles gained an *Allowed Languages* setting so automatic
  grabbing can be restricted to the languages you actually read.
- **Manual grabs bypass the identification pipeline.** A release you picked by hand is imported
  as the book you chose, rather than being re-matched and possibly reassigned.
- **Folder structure can override file tags** when the filename and folder agree, which fixes
  imports for files whose embedded metadata is wrong.
- **Search Series button** on the author details page.
- **Prefer Larger Files** download setting.
- **Release group has been removed throughout** — parser, file naming, custom format and repack
  specifications, notifications, API resources, and the interactive import UI. It carried no
  meaning for books and produced misleading matches. Applied by database migration 042.

### Fixed

- **Security: tracker passkeys are no longer written to log files.** The log scrubber matched
  only letters and digits, so a passkey containing a hyphen or underscore — as MyAnonamouse
  issues — was recorded in clear text. **If you have run an earlier build, rotate your tracker
  passkey**, as it may appear in existing logs.
- **Security: log files and backups always require authentication.** With *Authentication
  Required* set to *Disabled for Local Addresses*, a reverse proxy that does not forward the
  client address makes every request look local, leaving `/logfile/` and `/backup/` readable
  without credentials. Those paths no longer use that bypass. Check that your proxy sets
  `X-Forwarded-For`, or set *Authentication Required* to *Enabled*.
- **Author search and refresh recover automatically from upstream errors** rather than failing
  until the container is restarted.
- **Authors with initials are found again.** MyAnonamouse stores initialed names with spaces
  ("C J Cherryh"), so searches for "C.J. Cherryh" previously returned nothing.
- **Release descriptions display as readable text.** Uploaders write descriptions in BBCode, in
  HTML pasted from publisher pages, or both; markup is now stripped rather than shown raw.
- **Author name is included in MyAnonamouse book searches**, which narrows results and stops
  unrelated books being returned for common titles.
- **Bibliotik authentication.** The session cookie is read and sent correctly; logins no longer
  silently fail.
- **Author search falls back** to a direct author query when Goodreads returns no suggestions.
- **Re-running a search no longer returns a stale empty result** from cache.
- **Rescan after a refresh is scoped to that author's folder** instead of every root folder,
  which makes refreshes dramatically faster on large libraries.
- **Hardlinks are respected in Auto import mode** rather than falling back to copying.
- **Books with subtitles after a dash** match more reliably during identification.
- **Manual grab history** records the release source correctly.
- **Completed downloads** no longer error when the associated book has been removed.
- **Quality profiles** gained an `AllowedLanguages` column via database migration 043.

## [10.0.0] - 2026-03-18

The first readarr-rresurrected release: a working fork of the retired Readarr, with a
self-hosted metadata service bundled into the same container.

### New

- **Bundled metadata service.** `bookinfo` runs alongside Readarr in one image, replacing the
  defunct Readarr cloud API. No second container and no configuration.
- **Progressive book loading.** Works appear in the UI as Goodreads pagination proceeds in the
  background, instead of waiting for a full author fetch.
- **MyAnonamouse as a native indexer**, with correct title and author parsing.
- **Series data** populated from per-work Goodreads URLs.
- **Amazon KCA passthrough** for direct Goodreads integration, added by database migration 041.

### Fixed

- Ancient publication dates (for example, year 79 AD) no longer crash author refresh.
- Books are never auto-deleted during a metadata refresh, since a partial remote response is
  not authoritative.
- Duplicate background pagination tasks per author are prevented.
- Author images populate from the Goodreads profile image field.
- `CreateEmptyAuthorFolders` is respected.
- PDF tag reading no longer crashes on a circular reference.

[Unreleased]: https://github.com/ricetim/readarr-rresurrected/compare/v11.0.3...HEAD
[11.0.3]: https://github.com/ricetim/readarr-rresurrected/releases/tag/v11.0.3
[11.0.2]: https://github.com/ricetim/readarr-rresurrected/releases/tag/v11.0.2
[11.0.1]: https://github.com/ricetim/readarr-rresurrected/releases/tag/v11.0.1
[11.0.0]: https://github.com/ricetim/readarr-rresurrected/releases/tag/v11.0.0
[10.0.0]: https://github.com/ricetim/readarr-rresurrected/releases/tag/v10.0.0
