# Yapit Architecture

## System Overview

```mermaid
flowchart TD
    CF["Cloudflare (CDN, R2)"] --> Traefik["Traefik (TLS, mTLS)"]
    Traefik --> Frontend

    subgraph swarm ["Docker Swarm"]
        Frontend["Frontend · Nginx<br/>(React SPA, /api proxy)"] -->|"/api/*"| GW

        subgraph GW ["Gateway (FastAPI)"]
            direction LR
            API["REST API · WebSocket"]
            BG["Background tasks<br/>(consumers, dispatchers, scanners)"]
        end

        GW --> PG[(Postgres)] & Redis[(Redis)] & SQLite[(SQLite Caches)]
        GW --> TS[(TimescaleDB)]

        GW --> Defuddle["Defuddle<br/>(the one fetcher, website extraction)"] --> Smoke["Smokescreen (SSRF proxy)"]

        Redis -->|pull jobs| TTS["TTS Workers<br/>(Kokoro, OpenAI-compat)"]
        Redis -->|pull jobs| YOLO["YOLO Figure Workers"]
    end

    VisionAPI["Vision API<br/>(Gemini, OpenAI-compat)"] ~~~ Stripe

    GW <-->|extraction| VisionAPI
    GW <-->|billing| Stripe
```

**Traefik** runs on the VPS outside the stack, ends TLS and routes `yapit.md` to the frontend, the only service with Traefik labels.
**Frontend** is nginx (`frontend/nginx.conf`) serving the SPA and proxying `/api/*`, WebSocket included, to the gateway.
Self-host mounts `frontend/nginx.selfhost.conf` instead; dev skips nginx and Vite's dev server proxies `/api`.

**Gateway** is a FastAPI process handling all HTTP/WebSocket traffic,
sign-in included, plus background tasks (result consumer, billing consumer, cache persister,
audio job feeder, OpenAI-compat TTS dispatchers, visibility scanners).

**Workers** pull jobs from Redis queues and push results back. The gateway
never pushes to workers directly — any machine with Redis access can be a
worker. Kokoro and YOLO run as separate containers. OpenAI-compatible TTS
dispatchers run inside the gateway (just HTTP calls).

**Storage:**

| Store | Role |
|-------|------|
| Redis | Job queues, inflight tracking, pubsub, audio hot cache (300s TTL) |
| SQLite | Audio cold cache (persistent, LRU-evicted), document cache, extraction cache |
| Postgres | Documents, blocks, variants, billing, user data, accounts and sessions |
| TimescaleDB | Metrics and events |


## Auth

The gateway signs people in itself.
People sign in by email, with a link or a code; signing in starts a session
whose opaque token lives in an HttpOnly cookie, and the gateway looks the
token's hash up in Postgres on every request. Scripts send an API token as
`Authorization: Bearer`. With `AUTH_ENABLED=false` (single-user selfhost)
every request is one static user. Details in [[auth]].

```mermaid
sequenceDiagram
  participant B as Browser
  participant G as Gateway
  participant DB as Postgres
  participant M as SMTP
  B->>G: POST /v1/auth/email/start {email}
  G->>DB: insert emailchallenge (hashes of link token and code)
  G->>M: one mail with a link and a 6-digit code
  G-->>B: 202, same answer whether the account exists or not
  alt link
    B->>G: POST /v1/auth/email/verify {token}
  else code
    B->>G: POST /v1/auth/email/verify {email, code}
  end
  G->>DB: consume the challenge, find or create the useraccount
  G->>DB: insert authsession (hash of the session token)
  G-->>B: 200 + Set-Cookie yapit_session
  B->>G: later requests carry the cookie
  G->>DB: look up authsession by the token's hash
```

## Document Processing

### Input paths

Content enters as URLs, file uploads, or raw text. All paths produce markdown.

```mermaid
flowchart TD
    T["Text input"] --> TEXT["POST /text"]
    U["URL input"] --> P1["POST /prepare<br/>Download + cache by URL hash"]
    F["File upload"] --> P2["POST /prepare/upload<br/>Cache by content + source URL"]

    P1 & P2 --> META["Return hash + metadata<br/>(page count, title, cost estimate)"]

    META --> W{"Content type?"}
    W -->|HTML| WS["POST /website<br/>(defuddle service)"]

    W -->|PDF / image| DOC_AX{"arXiv URL?<br/>(and not ai_transform)"}
    DOC_AX -->|Yes| AX_HTML{"HTML version<br/>available?"}
    AX_HTML -->|Yes| DEFUDDLE["defuddle service<br/>(arxiv.org/html/)"]
    AX_HTML -->|No| PYMUPDF["PyMuPDF<br/>(free PDF fallback)"]
    DOC_AX -->|No| AI{"AI extraction?"}
    AI -->|Yes| GEM["Gemini<br/>(vision-based, paid)"]
    AI -->|No| PYMUPDF

    TEXT & WS & DEFUDDLE & PYMUPDF & GEM --> MD["Markdown"]
    MD --> PARSE["Parse + Transform → blocks"]
```

Document creation is two steps: `/prepare` downloads and caches content,
returning metadata (page count, title, cost estimate). The frontend shows
this to the user, then calls the create endpoint with the cache key.

### Website extraction

```mermaid
flowchart TD
    URL["URL"] --> F["POST /prepare: fetch, once (POST /fetch)<br/>bytes cached with the URL after redirects"]
    F --> W["POST /website: the cached bytes<br/>(POST /extract-fetched)"]
    W --> S1["Static<br/>linkedom + defuddle"]
    S1 --> C1{"wordCount > 0?"}
    C1 -->|Yes| SVG{"inline SVG?"}
    SVG -->|No| RESOLVE["Resolve relative URLs"]
    SVG -->|Yes| PWS["Playwright, figures styled<br/>(static result if it loses text or fails)"]
    PWS --> RESOLVE
    C1 -->|No| PW["Playwright (Chromium), served the fetched document<br/>defuddle bundle"]
    PW --> RESOLVE
```

All fetches go through Smokescreen SSRF proxy, under one user agent, after a `robots.txt` check, and signed where a key is set ([[web-bot-auth]]). The page is requested once, at `/prepare`: a refusal there ends it, and `/website` extracts the bytes the gateway cached, Chromium rendering them where it is needed. Static path handles most content sites.
Playwright fallback for JS-rendered SPAs where HTML is an empty shell, and for pages with inline SVG figures, whose look only a browser that loads the stylesheet sees.

### AI extraction

Gemini vision-based extraction for PDFs and images. Pages are processed in
parallel, cached per-page — re-extracting a 100-page PDF where 3 pages
changed only re-processes those 3. YOLO figure detection runs first to
identify charts, diagrams, and figures that PyMuPDF can't extract.

```mermaid
sequenceDiagram
    autonumber

    participant Browser
    participant Gateway
    participant External

    Browser->>Gateway: POST /prepare {url}
    activate Gateway
    Gateway->>External: POST /fetch to the extraction service (through Smokescreen)
    External-->>Gateway: content, streamed
    Note over Gateway: Cache by URL hash
    Gateway-->>Browser: {hash, metadata, uncached_pages}
    deactivate Gateway

    Note over Browser: Show page count, title,<br/>estimated extraction cost

    Browser->>Gateway: POST /document {hash, ai_transform=true}
    activate Gateway
    Note over Gateway: Keep content hash, pages,<br/>AI or not, prompt hash under extraction_id
    Gateway-->>Browser: 202 Accepted {extraction_id}

    par Per-page (asyncio.as_completed)
        Gateway->>External: YOLO figure detection (queue → worker)
        External-->>Gateway: figure URLs
        Gateway->>External: Gemini API (page PDF + figures)
        External-->>Gateway: markdown
        Note over Gateway: Cache per page
    end
    deactivate Gateway

    loop Poll until complete
        Browser->>Gateway: POST /extraction/status {extraction_id}
        alt Still processing
            Gateway-->>Browser: {completed: [0,1,3], status: "processing"}
        else All pages done
            activate Gateway
            Note over Gateway: Parse markdown → blocks → Postgres
            Gateway-->>Browser: {status: "complete", document_id}
            deactivate Gateway
        end
    end
```

Batch mode submits all pages to the Gemini Batch API instead (50% cost
reduction), with a background poller checking for completion.

### Markdown → blocks

Parsed by markdown-it-py (CommonMark + extensions). The transformer walks
the AST and produces typed blocks with HTML for display and audio chunks
for TTS. Speakable block types: heading, paragraph, list, blockquote,
image captions, footnotes. Non-speakable: code, math, tables.

Custom HTML tags route content between display and speech:
`<yap-show>` (display only), `<yap-speak>` (TTS only),
`<yap-cap>` (image captions, both). Long blocks are split at sentence →
clause → word boundaries to keep synthesis chunks short.


## TTS Pipeline

Two synthesis paths, same interface:
- **Server**: WebSocket → Redis queue → worker → result consumer → cached audio over HTTP
- **Browser**: Kokoro.js in a Web Worker (WASM/WebGPU). Audio stays in memory. Free, private, Kokoro-only.

### Synthesis lifecycle

```mermaid
sequenceDiagram
    autonumber

    box Client
        participant Browser
    end
    box Backend
        participant Gateway
        participant Redis
    end
    box Workers
        participant Worker
    end

    Browser->>Gateway: synthesize {block_indices, model, voice}
    activate Gateway

    Note over Gateway: For each block:<br/>variant_hash = hash(text + model + voice + params)

    alt Cached (Redis or SQLite)
        Gateway-->>Browser: status: cached + audio_url
    else Already in-flight
        Note over Gateway: Subscribe to existing job
        Gateway-->>Browser: status: queued
    else New job
        Gateway->>Redis: Queue job
        Gateway-->>Browser: status: queued
    end
    deactivate Gateway

    Worker->>Redis: Pull job from queue
    activate Worker
    Note over Worker: Synthesize audio<br/>(Kokoro or OpenAI-compat API)
    Worker->>Redis: Push result
    deactivate Worker

    activate Gateway
    Note over Gateway: Result consumer picks up result

    alt Success
        Gateway->>Redis: SET audio (hot cache, 300s TTL)
        Gateway-->>Browser: status: cached + audio_url
        Note over Gateway: Push billing event (async)
        Note over Gateway: Push persist event (async)
    else Error / Empty
        Gateway-->>Browser: status: error or skipped
    end
    deactivate Gateway

    Note over Gateway: Cache persister: batch-write<br/>Redis audio → SQLite (background)

    Browser->>Gateway: GET /v1/audio/{hash}
    Note over Gateway: Redis first → SQLite fallback
    Gateway-->>Browser: audio/ogg bytes
```

### Result processing

Three isolated consumers process results in parallel:

```mermaid
flowchart LR
    RES["tts:results"] --> RC["Result consumer<br/><b>hot path</b>"]
    RC --> REDIS_SET["Redis SET audio<br/>(sub-ms)"]
    REDIS_SET --> NOTIFY["Notify client<br/>(pubsub → WS)"]
    NOTIFY --> BILL["Push to<br/>tts:billing"]
    NOTIFY --> PERSIST["Push to<br/>tts:persist"]

    BILL --> BC["Billing consumer<br/><b>cold path</b>"]
    BC --> PG[(Postgres<br/>usage + metadata)]

    PERSIST --> CP["Cache persister<br/><b>batch writes</b>"]
    CP --> SQLite[(SQLite<br/>cold cache)]
```

- **Result consumer** (hot path): Redis SET + notify. No disk I/O. Sub-ms.
- **Billing consumer**: Drain-on-wake batching. Own Postgres pool, can never starve the request path.
- **Cache persister**: Drain-on-wake batching. N rows in one SQLite transaction = one fsync instead of N.

### Workers

**Kokoro** (local model): Sequential processing, one job per replica. Runs
in its own container. Replica count scales with CPU cores.

**OpenAI-compatible** (API model): Parallel dispatching inside the gateway.
One async task per job, unlimited concurrency.

### Reliability

```mermaid
flowchart TD
    subgraph vis ["Visibility Scanner"]
        VS["Detect stuck jobs<br/>(processing > timeout)"]
        VS --> RETRY{"Retries left?"}
        RETRY -->|Yes| REQUEUE["Re-queue"]
        RETRY -->|No| DLQ["Dead letter queue"]
        DLQ --> ERRSUB["Notify subscribers<br/>of failure"]
    end

```

### Frontend playback

State machine decoupled from React, bridged via `useSyncExternalStore`.
Prefetches 8 blocks ahead. Audio and synthesis are injected dependencies —
the engine doesn't know if audio came from server or browser synthesis.

Server synthesizer batches per-block calls into a single WebSocket message.
Audio playback uses `HTMLAudioElement` directly (not Web Audio API) because
`AudioBufferSourceNode.playbackRate` changes pitch with speed.


## Key Design Decisions

**Pull-based workers**: Workers pull from Redis queues. Faster workers
naturally pull more. Any machine with Redis access can be a worker. The
gateway doesn't need to know how many workers exist.

**Content-addressed cache**: Audio keyed by `hash(text + model + voice + params)`,
not by document or user. Two users reading the same article with the same
voice share cached audio.

**Redis-first audio serving**: Recently synthesized audio is served from
Redis (sub-ms). SQLite is the durable cold cache. The cache persister
batch-writes in the background — one fsync per batch instead of per row.

**Three-path result processing**: Hot path (Redis + notify) has zero disk
I/O. Billing and cache persistence run independently with their own
resources. No path can starve another.

**Duplicate prevention**: Inflight keys are atomically deleted at the start
of result processing. If a job completes twice (original + retry), only the
first to delete the key proceeds.

**Prepare/create split**: Document creation is two API calls. `/prepare`
downloads and caches content, returns metadata. The create endpoint uses
the cache key. Frontend shows costs before starting extraction.


## Deployment

Docker Compose with layered overrides:

```
docker-compose.yml                Base: all services + worker definitions
  └── docker-compose.dev.yml      Dev: host ports, volume mounts, stripe-cli
  └── docker-compose.selfhost.yml Selfhost: frontend, persistent volumes
docker-compose.prod.yml           Prod, standalone: Swarm mode, Traefik labels, ghcr.io images
```

Production runs on Docker Swarm (single node). A push to `main` runs lint
and tests and pushes the changed images to ghcr.io; `make deploy` moves prod
onto them and checks its health.

Worker replica counts are configured via env vars. External workers connect
via Tailscale VPN.
