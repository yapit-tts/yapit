# Changelog

## Unreleased

* Added a custom colour scheme: the appearance settings hold a prompt for any AI and a box for its answer. The scheme follows your account to every device. An AI with a shell can send it itself with `yapit set-scheme` and your API token, and `yapit get-scheme` prints the one that is set. A page that is open changes a few seconds after a scheme is sent.
* The app now says when there is something new, in a row of the sidebar that moves into the menu once you have seen it, and now and then in a banner at the foot of the page. What's new, in the menu beside About, keeps the list. A selfhost shows the news of the version it runs and asks no server for it.
* A page no longer flashes light for a moment while it loads in a dark theme.
* Playing a long book no longer holds up everyone else on the server. Before, each request for audio from a book as long as *War and Peace* stopped all other requests for several seconds.
* Opening the library no longer makes the server load the whole text of every document it lists, several megabytes for a long book.
* Selfhosts updating from v1.2.1 or earlier: let batch extractions finish first. A batch still running then never becomes a document, and its status page only says that the check failed.

## v1.3.0 — 2026-12-26

* **Security:** an uploaded EPUB could make the server read image files from its own disk and fetch addresses on its internal network, and show them to the uploader. EPUBs are now converted sandboxed, with images taken only from the book itself. Every release up to v1.2.1 is affected, so selfhosts should update.
* When two readers submit the same large PDF for batch extraction at the same time, each now gets their document. Before, the first one's status page stopped working and their document never arrived.
* A large PDF being prepared for batch extraction when the server restarts is now finished first, for up to two minutes, or its status page says it failed. Before, the page could wait for two days. Batches are no longer made and billed twice when an old and a new server run side by side during an update.
* A document being extracted when the server restarts is now finished first, for up to two minutes, or its reader is told to try again. Before, the page kept waiting for a document that never came. Pages extracted by then are charged once and kept for the next try.
* An EPUB that takes too long or too much memory to convert is refused with a message that says which. Before, it said only that the extraction failed.
* Audio that is finished at the moment the server stops for an update now reaches its listener. Before, it could be lost, and the block stayed silent.
* A block that an OpenAI-compatible speech server is speaking when Yapit stops for an update is now spoken again after the restart. Before, it stayed silent for up to ten minutes.
* Audio being saved to the disk cache when the server stops for an update is now saved first. Before, it could be synthesized and billed a second time.
* EPUB images with brackets or an ampersand in their file name now show.
* The home page, tips, about, plans, terms, privacy and fetcher pages can be read without JavaScript, each with its own title and description, so search engines and AI assistants see what they say.
* ChatGPT, Claude and Perplexity get a shared document's text when someone hands them its `/listen/<id>` link. Shared documents stay out of search results.
* `/llms.txt` says how to add documents from a script, links to markdown, and says where the current prices are, as the plans page does for a reader without JavaScript. A selfhost's pages no longer name yapit.md as their address.
* A yearly plan now gives its AI tokens and premium voice characters every month, as the monthly plan does, and what a month leaves unused rolls over into the next. The subscription page shows when usage resets, next to the renewal date.
* Batch mode is no longer offered for images, where it always failed, and the API refuses it with a message that says it takes PDFs only.
* An equation that stands alone in a list item with a list under it now shows. Where the item has spoken text too, that holds for documents added from this release on.
* A link to an empty file is refused with a message that says so.
* Warnings and errors from the libraries the gateway uses are in `gateway.jsonl` again.

## v1.2.1 — 2026-12-26

* Free PDF extraction now leaves out page numbers and the titles printed on every page, which were read aloud in the middle of sentences. A sentence that crosses such a page break is read as one. Lines it is not sure about stay, and so do slide titles.

## v1.2.0 — 2026-12-25

* Free PDF extraction now speaks words hyphenated at a line end whole: "architec-" and "tures" become "architectures", while "well-developed" keeps its hyphen. The rest of the document decides which it is. This also covers scans with a text layer, column breaks and page breaks.  #105
* Fixed free PDF extraction skipping text between two dollar amounts, which was taken for a formula and so never read aloud. Lines of "=" or "-" no longer turn the text above them into a heading, and ligatures ("ﬁ") come out as letters.
* A sentence that runs over a page break is now read as one, with free extraction and with AI Transform; before, every page started a new paragraph. Documents added before this release keep the old text until added again.
* Fixed PDFs over 1,500 pages never opening after extraction, with nothing shown.
* A dollar amount on a web page is no longer read as math, so text between two prices is shown and spoken.
* Updated defuddle 0.19.6 → 0.19.13. Images wrapped in a link show as images, and a caption that only repeats its image's description is read once.
* Charts in web pages keep the colours, dashes and fonts the site gives them, and drawn canvases show as images.
* Fixed links and images on web pages that broke on a title, on parentheses in the address, or on brackets inside a formula.
* A link pasted again is fetched anew once the stored copy is older than `LINK_MAX_AGE_S` (10 minutes on a selfhost) instead of showing the old copy forever.
* Fixed playback jumping over a block when you seek while it is being synthesized. Error messages now name the failure that stopped playback.
* Holding Ctrl (Cmd on a Mac) shows each control's keyboard shortcut beside it, and Ctrl+Enter in the home textbox starts listening.
* Every link is now downloaded by the extraction service, so `robots.txt`, the user agent and the request signatures apply to PDFs and other files as they did to web pages.
* Postgres, TimescaleDB and Redis images are pinned by digest, so a database restarts only when a release changes its image.

## v1.1.0 — 2026-11-24

* Added **Generate in background**: the audio-file button in a document's header (or `g`) opens a panel where you tick sections and a server voice, and the server generates their audio whether or not a tab stays open. Playback of those sections then starts without waiting, at any speed. A listener's block is always taken before a job's, each user runs one job at a time, and the playback bar shows the job's progress. It needs a voice that runs on the server; audio made in the browser is not kept.  #102
* Added saving a document's audio as one **M4B or MP3** file with a chapter per ticked section, from the same panel, once those sections are generated. The panel shows the build's and the download's progress: a five-minute document builds in about a second, a ten-hour book in about two minutes. Saving needs an account; a single-user selfhost without auth saves as before. Files are kept for a day and together take at most `AUDIO_EXPORT_MAX_SIZE_MB` (5 GB by default), the oldest deleted first.
* Kokoro's audio is now stored as mono at 32 kbps where it was two identical channels at 48 kbps, about a third smaller. In a blind test it was not told apart from the old audio. Audio already cached stays as it is and keeps playing.
* Added keys for the document header: `c` copies the markdown, `d` opens the download menu, `g` opens Generate in background. Keys on the reading page now leave combinations with Ctrl, Cmd or Alt to the browser; before, Ctrl+K opened search and also skipped back a block.
* Added sign-in with a passkey (a security key, or one kept by your device or password manager), beside the emailed link. Passkeys are added, renamed and removed on the account page. They are off where browsers refuse them: a selfhost without auth, or over plain http away from localhost.
* Yapit's page fetcher now identifies itself as `Yapit/1.0`, obeys `robots.txt`, and signs its requests (Web Bot Auth) where the instance has a signing key, so sites behind Cloudflare can let it through once Cloudflare has verified it. A page that `robots.txt` disallows is refused with a message that says so, and a bot-protection challenge is reported as one where it read "forbidden". `/bot` describes the fetcher.
* A chart or diagram written into a web page as inline SVG now shows as an image and is read by its label, where it was dropped or read out as text.
* When the AI Transform provider is out of credit, uploads say "AI Transform is unavailable right now" where they showed a generic failure, and the gateway emails `OPS_ALERT_EMAIL`, at most once an hour.
* `make self-host` now adds settings that an upgrade introduced to `.env.selfhost` with the example's values, where it stopped and listed them.
* Fixed selfhosts on podman never becoming healthy: the defuddle and gateway healthchecks now pass on podman 4.9 to 6.1 with docker-compose and podman-compose.  #100
* Security: the frontend image moved to nginx 1.31.9, which fixes the flaws published on 2026-11-18 (CVE-2026-123007 among them); none was reachable in yapit's configuration.
* Worker images now build from committed lockfiles, so a broken release on PyPI can no longer break an image build.

## v1.0.1 — 2026-11-10

* Fixed upgrading a selfhost from before v1.0.0: its database still held the Stack Auth schema every selfhost was set up with, auth or no auth, and the v1.0.0 migration crashed on it, so the gateway never became healthy. #99
* `make self-host` now stops before starting anything when `.env.selfhost` lacks a key that `.env.selfhost.example` has, and names each missing key.
* A migration that fails while the gateway starts now shows its traceback in the gateway log; before, the gateway died without an error.
* Added a search button to the sidebar that opens the command palette.
* Updated dependencies with open security alerts, among them Pillow, vite and undici in defuddle.

## v1.0.0 — 2026-10-28

* **Breaking for selfhosters:** Yapit now signs people in itself, and the Stack Auth and ClickHouse containers are gone. `make self-host-auth` is removed: a multi-user selfhost is `make self-host` with `AUTH_ENABLED=true` and SMTP settings (`docs/auth.md`, Multi-user selfhost). The gateway refuses to start until `.env.selfhost` holds `APP_URL`, `SMTP_*`, `GOOGLE_*` and `GITHUB_*`, empty where unused; copy them from `.env.selfhost.example`. On a database that ran Stack Auth, the upgrade copies its users with their ids and then drops Stack Auth's tables, so take a `pg_dump` first. Everyone signs in once more.
* Replaced passwords with sign-in by an emailed link or 6-digit code, beside Google and GitHub. The code is in the email's subject, so it shows in a notification without opening the mail. Password users sign in by email to the same account. GitHub sign-in works again.
* Added account settings to the account page: name, email change, connecting and disconnecting Google and GitHub, and API tokens for scripts and yapit-cli, which reads its token from `YAPIT_TOKEN`.
* A sign-in email that fails to send now fails the request and logs an error, where Stack Auth's queue kept failed emails without a word.
* Added `make users`, `make user-stats` and `make retention`: a terminal view of who signed up and when, how they sign in, when they were last active, and how many come back, read from the database (`scripts/user_stats.py`, `--database-url` for a selfhost).

## v0.4.9 — 2026-10-26

* Updated defuddle 0.19.5 → 0.19.6. Embedded media, SVG, superscripts and complex tables that an extracted web page keeps as HTML no longer carry unsafe links or event handlers, and no longer contain text that renders as Markdown links.  #98

## v0.4.8 — 2026-10-13

* Security: updated PyMuPDF 1.26.7 → 1.28.2, which bundles MuPDF 1.28.2 instead of 1.26.12. The old MuPDF computed an image's row size in 32 bits, so a crafted PDF image could overflow it into an out-of-bounds heap write, with possible code execution (CVE-2026-3308). Uploaded PDFs reach that code when figures are detected and images extracted for AI extraction.
* Free PDF extraction no longer breaks sentences at indented lines. MuPDF 1.28 starts a new paragraph at every line that begins further right than the one above, so references and index entries with a hanging indent, or a line justification nudged right, would have been read as two paragraphs; those lines now rejoin their sentence. Indented first lines of real paragraphs now start a new paragraph more reliably than before. Free extraction is also about 10% faster.
* Security: updated the browser used to render JavaScript-heavy pages — Playwright 1.63.0 → 1.64.0, which bundles Chromium 156 instead of 153. This browser loads untrusted pages; Chromium 153.0.8010.36 fixed a V8 out-of-bounds write exploited in the wild (CVE-2026-87491), which our 153 build predated.
* Updated defuddle 0.19.4 → 0.19.5 — lazy-loaded images in extracted web pages (Wikipedia's among them) now point at the image instead of its description page, image URLs containing parentheses no longer cut the link short, and `javascript:` links are dropped.

## v0.4.7 — 2026-10-03

* Signed-in requests answer faster, audio fetches and the playback connection included: the server now checks the sign-in token itself instead of asking the auth service on every request, a call that took 34 ms at the median and over 100 ms for one request in a hundred.
* Security: updated the XML parser behind defuddle's MathML-to-LaTeX conversion (`@xmldom/xmldom` 0.9.10 → 0.9.12), which now runs on every extracted page carrying math. The old version parsed and serialized malformed input in quadratic time and accepted names that bypassed its well-formedness checks (GHSA-6mj3-qw4j-hgrw, GHSA-g53g-w8rj-fmg7, GHSA-93r5-fhx6-vmg9 among them).
* Updated defuddle 0.19.3 → 0.19.4 — extracted web pages keep their punctuation where the site had it: no stray space before an em dash, a curly quote or an apostrophe, and none around subscripts, superscripts and inline code ("Popper's", "m³", "ViT-g₃₈₄"). Code blocks containing their own triple-backtick fences arrive intact instead of littered with backslashes, and content a site renders into a shadow root is now extracted instead of dropped.
* Fixed EPUBs showing small icons as full-size images: a book made with tex4ebook put a YouTube logo and a channel mark around every video link, each drawn at text size from a much larger file. An image the EPUB declares at 32 px or smaller now appears as its alt text, or not at all when it has none. EPUBs added before this fix keep the old rendering until added again.
* Placeholder alt text that conversion tools write on every image ("PIC", "image", "Image 3") is no longer read aloud, whatever the document's source.
* Security: fixed a web page taking down the page extractor. A compressed page that inflates to hundreds of MB (510 KiB on the wire, 512 MiB decoded in testing) crashed the defuddle service on every request that named it: undici 7 throws an uncatchable assertion when the server closes the connection while a large body is still being decompressed (nodejs/undici#5360, fixed only in 8.x). Updated undici 7.29.0 → 8.11.2, and page reads now stop at the 20 MiB limit while the page is decompressed instead of after the whole body is in memory.
* Security: updated axios 1.18.0 → 1.20.0, react-router 7.18.1 → 7.18.4, urllib3 2.7.0 → 2.8.0, anyio 4.12.1 → 4.14.2 and aiohttp 3.14.1 → 3.14.3 past their open advisories; none was reachable the way yapit uses these libraries.
* An agent that asks for markdown (`Accept: text/markdown`) now gets a shared document at `/listen/<id>` as its markdown export, and the home page as a short markdown description of yapit. `robots.txt` declares content signals: search and AI input allowed, AI training not, since shared documents are mostly other people's writing.
* Added `/llms.txt`. Missing files under `/.well-known/` now answer 404 instead of the app's page with a 200, which crawlers parsed as the file.

## v0.4.6 — 2026-09-14

* Fixed free PDF extraction taking minutes on scanned books (Internet Archive and similar): text extraction was decoding every page image only to discard it. A 420-page scan went from 312 s to under a second, and while it ran, every other request to the server was stalled with it. #95
* The AI-extraction token estimate no longer runs when the account has no OCR tokens to begin with — it answers at once. The estimate itself had the same image-decoding cost on scanned pages (53 s for the same book, now 0.03 s); scanned pages are now recognised from the image's shape and size instead of its placement. #95
* Re-extracting a document with AI when some of its pages are already cached no longer re-extracts (and re-bills) the cached pages, and the up-front token check counts only the pages still to extract — a partly cached document is no longer refused for tokens it would not have spent. #96
* Playback now stops after three blocks in a row fail to synthesize, instead of silently skipping through the whole document (and saving a reading position the listener never reached); the synthesizer's own banner says what failed and offers the cloud voice. Blocks with nothing to voice (symbols, dashes, emoji) are skipped by the in-browser voice without counting as failures, as the server voices already did. #95
* Position saves are capped at one per two seconds while playing, with the resting position saved immediately on pause and on leaving the page. The save itself no longer loads the whole document to update one field. #95

## v0.4.5 — 2026-09-08

* Fixed every cache write taking about a minute once the audio cache grew to several GB — the size check on each commit summed entry sizes by reading through every stored blob. It now reads a small index instead; the same scan was also behind `/documents/prepare` slowing to 5–6 s. The index is built once when the gateway first starts on an existing cache file.

## v0.4.4 — 2026-09-08

* Security: updated the browser used to render JavaScript-heavy pages — Playwright 1.62.1 → 1.63.0, which bundles Chromium 153 instead of 151. This browser loads untrusted pages; Chromium 152 fixed a V8 type-confusion bug exploited in the wild (CVE-2026-85046) and a sandbox-escaping ANGLE use-after-free (CVE-2026-79282).
* Security: the SSRF proxy (smokescreen) that fronts every web-page fetch is now compiled with a supported Go toolchain (1.23 → 1.27) on Alpine 3.23. Go 1.23 left support in 2025-08, so the binary lacked a year of `net/http` and `crypto/tls` fixes, among them an HTTP/2 client hang (CVE-2026-33814) and TLS KeyUpdate flooding (CVE-2026-56862).
* Fixed a hidden browser tab with nothing playing reconnecting its WebSocket in a loop — hundreds of connect/disconnect pairs a day per idle tab. It now reconnects when the tab becomes visible or has something to send.
* Fixed over-long document titles, file names and URLs surfacing as an unhandled 500 — document-derived values are truncated, client-supplied ones rejected with a proper error.
* HTML uploaded from the browser now keeps its source URL, so root-relative links in the extracted content resolve and the document records where it came from.
* Metrics profile: the metrics writer emits an hourly `heartbeat` event while idle, so the health report can tell a quiet day from a dead metrics pipeline instead of guessing from log activity (which produced a false "pipeline down" every idle day).
* Updated defuddle 0.19.2 → 0.19.3 — footnote references no longer carry a stray space before the marker and footnote text keeps its trailing punctuation, so footnote-heavy articles read more cleanly. Ad, nav and ratings containers are stripped from more sites, as are "related stories" card blocks injected between paragraphs. Content is no longer dropped from sections whose class merely contains "logo" as a substring (e.g. "blogosphere").

## v0.4.3 — 2026-08-18

* Self-host on arm64 now actually gets the jemalloc allocator in the TTS and figure-detection workers — `LD_PRELOAD` pinned an x86-only library path, so arm machines silently fell back to glibc malloc (worse memory behavior on long-running workers).
* New `make self-host-smoke` — read-only health check of a running self-host stack: gateway, frontend proxy, and both workers. CI now boots the full self-host stack on an arm64 runner on every change, so Apple Silicon breakage is caught before it ships.

## v0.4.2 — 2026-08-18

* Fixed fresh self-host installs failing at gateway startup — database seeding collided with plan rows the migrations had already inserted, so a freshly migrated (empty) database hit a unique-constraint violation and the gateway never came up. Seeding now inserts only the missing plan tiers. #94
* Fixed `make self-host` on Apple Silicon / arm64 — the kokoro worker image failed to build (a dependency ships no arm64 wheel and the image lacked a C++ compiler to build it) and the gateway image downloaded an amd64-only pandoc package. #94

## v0.4.1 — 2026-08-18

* Security: updated the browser used to render JavaScript-heavy pages — Playwright 1.59.1 → 1.62.1, which bundles Chromium 151 instead of 147. This browser loads untrusted pages, so it picks up four Chromium majors of security fixes.
* Security: updated undici 7.28.0 → 7.29.0 (the HTTP client that fetches web pages) — Cache-Control parsing could disclose responses across users in shared caches, a blob-like request body could inject CRLF into headers, and the retry interceptor could desynchronize responses (GHSA-4cwx-7wf7-3272, GHSA-jr45-8vmc-qm54, GHSA-m8rv-5g2x-5cg5, GHSA-8xcm-r25x-g524, GHSA-v3r7-h72x-cjcm).
* Updated defuddle 0.19.1 → 0.19.2 — Wikipedia articles no longer lose every section after the first image row, X/Twitter extraction works again after their DOM changes, and extracted content now rejects `data:`/`blob:` URLs and keeps the `sandbox` attribute on iframes.
* Metrics recording now survives an unreachable metrics DB: events buffer and the writer retries with backoff instead of giving up permanently at startup. Only affects setups running the metrics profile.
* Plan page states storage limits in MB (the backend enforces bytes, not a document count) and no longer advertises a Voice/Basic document split that does not exist.
* Plan cards stack instead of squeezing into three columns until the viewport is wide enough for them, so feature lines stop wrapping several deep on tablets.

## v0.4.0 — 2026-08-02

* Fixed non-English Kokoro voices reading text with English pronunciation — each language now uses its own G2P pipeline; Japanese and Chinese (previously silent or spelling out "japanese letter"/"chinese letter") now work. #87
* Stale pre-fix audio for non-English voices is invalidated automatically (data migration changes their cache keys; old entries fall out of the LRU cache).
* Voice previews now speak the voice's own language instead of accented English.
* Word-level highlighting is now English-only: Spanish/French/Hindi/Italian/Portuguese voices previously showed highlighting (synced to the wrong-sounding audio); Kokoro's non-English pipelines don't produce word timestamps.
* Greatly reduced playback memory usage on long documents — audio stays Opus-encoded instead of being cached as decoded PCM, and the in-browser TTS worker now loads only when a browser voice is actually used.
* Billing consumer self-heals its Redis consumer group after Redis data loss; selfhost Redis now persists to a volume (append-only) so unacked billing events survive container recreation.
* Disabled ClickHouse self-telemetry logs — they grew unbounded (97GB on prod). Only affects auth-enabled setups.
* `GET /documents/{id}` now returns `created` (used by the yapit CLI to record when a source was captured).
* **Breaking (selfhost):** New required env var `RATELIMIT_ENABLED` — add `RATELIMIT_ENABLED=true` to your `.env.selfhost` (see `.env.selfhost.example`), or the gateway will fail to start.

## v0.3.2 — 2026-07-20

* Security: updated python-multipart 0.0.22 → 0.0.32 (multipart upload parser), aiohttp, pillow, urllib3, idna, mako (backend) and react-router (frontend) — all Dependabot-flagged vulnerabilities.
* Gateway image now installs dependencies pinned and hash-checked from `uv.lock` instead of resolving them at build time — selfhost builds are reproducible and match tested versions.

## v0.3.1 — 2026-07-17

* Security: updated starlette 0.50.0 → 1.3.1 (via fastapi 0.139) — `Form()` size limits are now enforced for urlencoded request bodies, closing a memory-exhaustion DoS on upload endpoints (GHSA-82w8-qh3p-5jfq).
* Security: updated axios 1.13.5 → 1.18.0 — prototype-pollution and header-injection hardening (GHSA-898c-q2cr-xwhg).

## v0.3.0 — 2026-07-16

* **Breaking:** Removed Inworld TTS integration — Inworld adapter, voices, and dispatcher deleted. Self-hosters using Inworld must switch to the OpenAI-compatible TTS adapter.
* Added Voice plan (€3/mo) — server-side Kokoro TTS without AI extraction.
* Added `/pricing` route (alias for `/subscription`).
* Removed Plus and Max subscription tiers (deactivated via migration).
* Word-level highlighting during Kokoro TTS playback. #78
* Added HTML file upload support; URL fetching now uses a browser-like user agent and no longer rejects HTML error pages (e.g. soft 404s).
* Added per-request `extraction_prompt` override for AI extraction; fixed extraction progress polling when a custom prompt is set. #86
* Document sidebar now paginates with infinite scroll instead of loading all documents at once. #84
* Browser tab shows the document title on the playback page.
* Updated defuddle 0.15.0 → 0.19.1 — improved web content extraction (MathML reconstruction, table fixes, new site extractors) and a security fix sanitizing site-extractor HTML output (GHSA-jg4p-g6xj-4qmf).
* Fixed signed-in users being silently downgraded to their anonymous identity after a failed token refresh (zero-quota errors, lost reading position on mobile).
* Fixed Stripe webhooks 500ing on subscriptions of deleted (anonymized) accounts.
* Fixed missing whitespace between audio chunks in rendered documents. #88
* Fixed EPUB conversion of Springer academic citations and Obsidian footnotes. #85
* Fixed async extraction errors being masked by a generic message — real reasons (quota, validation) now reach the client.
* Fixed crash when synthesizing degenerate text that produces empty audio.
* Fixed file extension leaking into the document title when the filename is used as fallback.
* Fixed transient Stack Auth connection failures with a shared HTTP client and retries.
* Fixed progress bar dropping blocks that precede the first section heading.
* Fixed quota banner re-appearing after switching to a free/local voice.
* Fixed URL submission racing format loading, bypassing AI transform selector.
* Fixed arxiv title fetch with retry and reduced timeout.

## v0.2.0 — 2026-04-02

* **Breaking:** Default self-hosting no longer requires Stack Auth, ClickHouse, or TimescaleDB — runs 7 containers instead of 10. Existing selfhosters: `cp .env.selfhost.example .env.selfhost` and re-add your custom config. #80
* Multi-user mode available via `make self-host-auth` (adds Stack Auth + ClickHouse containers).

## v0.1.0 — 2026-04-02

First tagged release. Selfhosters can pin to this tag for a stable baseline.

* Added OpenAI-compatible TTS support — connect any `/v1/audio/speech` endpoint (vLLM-Omni, Kokoro-FastAPI, AllTalk, etc.). #74
* Added OpenAI-compatible AI extraction — use any vision model for PDF/image processing (vLLM, Ollama, OpenRouter). #73
* Added custom extraction prompts — configure per-user prompts for AI document extraction. #77
* Added bionic reading mode. #76
* Added image upload support for AI extraction. #75
* Fixed self-hosted schema migrations — now uses Alembic instead of `create_all`, preventing crashes on upgrade when new columns were added.
* Fixed batch mode being force-enabled for non-Gemini extraction processors.
* Fixed AI transform toggle showing when no processor is configured.
* Removed RunPod overflow system. #79
* Improved `.env.selfhost.example` with better organization and comments.
