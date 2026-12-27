# Frontend

React SPA with Vite, shadcn/ui components, Tailwind CSS. See [[frontend-performance]] for large-document optimization patterns and measurement techniques.

## Public pages and prerendering

`frontend/src/publicPages.ts` lists the public pages with their titles and descriptions. `npm run build` renders each page's component to static HTML (`frontend/src/prerender.tsx`, written into `dist/` by `frontend/prerender.mjs`) and writes the sitemap from the same list; in the browser, `AppRoutes` sets the title from it on navigation.

- `dist/pages/*.html` are the public pages. `dist/index.html` is every other route: no canonical, and a text that says the app needs JavaScript and where a document's markdown is. nginx picks between them (`@page` in `frontend/nginx.conf`).
- **The browser never paints the static text.** An inline script in `index.html` marks the root element before the body is parsed, which hides the text, and React replaces it on its first render. So a page loads as it would without it.
- **A component renders with no browser there.** `prerender.mjs` stands in for `localStorage` and `navigator`; anything else a component reads while rendering (`window`, `matchMedia`) fails the build. `import.meta.env.SSR` is true only in that render: the FAQ uses it to be unfolded, the subscription page to list its plans without the prices, which come from the API, and to say where those are.
- `VITE_SITE_URL` is the origin in canonicals and the sitemap. `.env.selfhost` sets none, so a selfhost has neither, nor a link to yapit.md's prices.
- `make test-serving` builds the hosted and the selfhost image and checks what nginx answers to each kind of reader.

## What's new

`frontend/src/whatsNew.ts` holds the entries, for the `/whats-new` page, the sidebar's row and the banner.
It imports its pictures and films from `frontend/src/assets/whats-new`, so a changed one has a new address and no browser shows the old one.

- **Every entry has the row** above the plan in the sidebar, until the reader opens the list or puts the row away. It then flies into the user menu, where What's new is from then on.
- **An entry with a `banner` also has the banner**, a card on the start page with a picture and one line. Ending the banner leaves the row; seeing the list ends both.
- **What was seen is a date in `localStorage`, and so is which banner was ended** (`frontend/src/lib/newsSeen.ts`). A first visit starts at the newest entry's date. A browser that holds other keys of Yapit's but no date belongs to a reader from before there was news, who is shown it.
- **`noteVisit` runs in `main.tsx` before React renders**, because the home page stores a key as soon as it mounts, which would make every new reader look like a returning one.
- **The banner floats**, so it moves nothing, and shows on the start page alone.
- **`?settings=custom-theme`** on any page in `MainLayout` opens the settings over it at Custom theme, so a link reaches the setting without leaving the page.

## Playback Engine

Standalone state machine that owns all playback logic. Extracted from PlaybackPage's tangled useEffects into a pure module with dependency injection.

**Key files:**
- `frontend/src/lib/playbackEngine.ts` — state machine (play, pause, skip, seek, prefetch, cache)
- `frontend/src/hooks/usePlaybackEngine.ts` — React bridge: creates engine, synthesizers, WS. Does NOT subscribe to snapshots.
- `frontend/src/components/playbackOverlay.tsx` — sole snapshot subscriber via `useSyncExternalStore`. Owns DOM highlighting, scroll tracking, position save, progress bar, SoundControl, DocumentOutliner.
- `frontend/src/pages/PlaybackPage.tsx` — static shell: doc fetching, settings, keyboard handler, StructuredDocumentView. Never re-renders on cursor changes.
- `frontend/src/lib/synthesizer.ts` — `Synthesizer` interface (browser vs server) and its `SynthesisOutcome`
- `frontend/src/lib/browserSynthesizer.ts` — Kokoro.js Web Worker path
- `frontend/src/lib/serverSynthesizer.ts` — WebSocket path
- `frontend/src/lib/playbackEngine.test.ts` — unit tests (vitest)

**Architecture:** The engine exposes a `PlaybackEngine` interface (play/pause/stop/skip/seek/setVoice etc.) and a `subscribe`/`getSnapshot` pair for React integration. All I/O is injected via `PlaybackEngineDeps` (audio player, synthesizer), making the engine fully testable without DOM or network. PlaybackOverlay is the only snapshot consumer — PlaybackPage communicates with it via ref bridges (`scrollToBlockRef`, `currentBlockRef`, `handleBackToReadingRef`).

**Variant-keyed cache:** Audio is cached by `{blockIdx}:{model}:{voice}`. Changing voice invalidates entries. Changing document clears the entire cache (document identity is implicit).

**Synthesis outcomes:** `Synthesizer.synthesize` resolves to a `SynthesisOutcome` (`synthesizer.ts`): `audio`, `skipped` (nothing to voice), `failed` (with its own error and `recoverable` flag), or `cancelled`. The engine advances past a `skipped` or recoverably `failed` block, stops on an unrecoverable failure (usage limit) or after repeated failures in a row, and puts the failure that stopped it in the snapshot's `synthesisError`, which drives the banners. A `cancelled` outcome never moves playback and never marks a block as done.

**Cancellation pattern:** Voice change, stop, document change and every cursor move (seek, skip) cancel all pending synthesis, then re-request what the new position needs; the cursor move also tells the server to drop its queued jobs (see [[tts-flow]]). A request is settled only by its own outcome: the engine removes a `synthesisPromises` entry only when that entry is the promise settling, so a cancelled request cannot remove the re-request that replaced it.

**Audio output:** `AudioPlayer` (`frontend/src/lib/audio.ts`) plays through `HTMLAudioElement` directly (no Web Audio routing). Speed control via `audioElement.playbackRate` + `preservesPitch`. Volume via `audioElement.volume` (read-only on iOS — hardware buttons only). An `AudioContext` exists separately for `decodeAudioData`/`createBuffer` in synthesizers but is NOT on the audio output path.

**Gotcha — kokoro-js WebGPU requires transformers.js v4 override:** kokoro-js 1.2.1 (last release May 2025, unmaintained) ships transformers.js v3 which uses onnxruntime-web's WebGPU path. This produces invalid buffer validation errors on certain chunks, causing corrupted audio. We override to `@huggingface/transformers@4.0.0-next.4` (native WebGPU EP) in `frontend/package.json` `overrides`. v4 also changes `RawAudio`: use `.data` getter (always returns `Float32Array`) instead of `.audio` property. Remove the override if kokoro-js ever updates to v4 natively.

**Gotcha — HTMLAudioElement is required for pitch-preserving speed:** `AudioBufferSourceNode.playbackRate` changes speed AND pitch (chipmunk effect). Only `HTMLAudioElement` has `preservesPitch`. An intermediate SoundTouchJS approach was tried but had quality degradation above 1.6x. Don't go back to AudioBufferSourceNode for playback.

**Gotcha — do NOT route HTMLAudioElement through Web Audio (createMediaElementSource):** iOS Safari has a known bug (WebKit 211394) where `MediaElementAudioSourceNode` causes glitchy/choppy audio, especially with `playbackRate > 1`. Previous approach used this for GainNode volume control — caused audio to skip words, stutter on pause, and generally be unusable on mobile Safari. Volume slider is non-functional on iOS (audioElement.volume is read-only); this is acceptable since iOS users control volume via hardware buttons.

## Document Outliner

Right sidebar for navigating large documents. Shows section index from H1/H2 headings.

**Key features:**
- Collapse/expand sections — single toggle that hides content AND skips playback
- Collapsed sections show grayed heading with expand chevron, content hidden
- Footnotes get a synthetic "Footnotes" section (not a heading — uses `type: "footnotes"` block)
- Filtered playback — progress bar scoped to expanded sections only
- `expandedSections` is the single source of truth for visibility and playback
- Per-document section state persisted to localStorage (`{ expanded: [...] }`)
- Outliner panel open/closed state persisted to cookie via `useOutliner`

**Key files:**
- `frontend/src/components/documentOutliner.tsx` — section tree with collapse toggle
- `frontend/src/hooks/useOutliner.tsx` — outliner panel toggle state
- `frontend/src/hooks/useFilteredPlayback.ts` — maps visual↔absolute block indices
- `frontend/src/lib/sectionIndex.ts` — builds section tree from structured content
- `frontend/src/lib/filterVisibleBlocks.ts` — filters document blocks by section state

**Design:** H1/H2 are "major headings" that create collapsible sections. H3+ are styled headings within sections but don't create nesting. Binary classification (major vs minor) is more robust than requiring consistent H1/H2/H3/H4 hierarchy across independently-processed pages. Footnotes blocks are detected post-hoc and split into their own section — audio chunks live on nested `item.blocks[].audio_chunks`, not on `item.audio_chunks` or the block itself.

**Gotcha — footnotes audio chunk nesting:** The `footnotes` block has `audio_chunks: []` (always empty). The actual audio indices are on `footnotesBlock.items[].blocks[].audio_chunks`. This bit us when building the synthetic footnotes section.

**Gotcha — `data-audio-block-idx` dependency:**
Outliner navigation uses `scrollToBlock` → `findElementsByAudioIdx` which queries DOM for `[data-audio-block-idx="N"]`. If a block doesn't have this attribute, navigation silently fails (no scroll) but `currentBlock` still changes (buttons appear disabled). Don't remove this attribute to fix visual issues — find the actual root cause.

**Section headers are full audio blocks:** They're clickable for playback, hoverable for highlights, and get active styling. The collapse chevron is an *additional* affordance for expand/collapse, not a replacement for normal block behavior. See `structuredDocument.tsx` around line 1200.

**CSS alignment gotcha:** The highlight zone uses `padding-left` + `margin-left` (negative) to keep text position unchanged. If `blockBaseClass` has conflicting Tailwind margin (`-ml-1`), blocks with/without `data-audio-block-idx` will have different text alignment.

## Chrome DevTools MCP

Use Chrome DevTools MCP to visually verify changes, test user flows, and debug issues.

**Signing in:** any address at `localhost:5173/auth/sign-in`; the code and link are in the gateway log (`docker logs yapit-dev-gateway-1 | grep -A6 "not sent"`)
- MCP browser has separate session - sign-in required on first use
- If the browser is stale ("already running" error), ask the user to close it — don't try to pkill it yourself

**Key commands:**
- `take_screenshot` — see rendered UI
- `take_snapshot` — get DOM tree with element UIDs
- `click`, `fill`, `fill_form` — interact using UIDs from snapshot
- `list_console_messages` — check for JS errors/warnings
- `resize_page` — test responsive (375x812 for mobile, 1280x800 for desktop)

**Use for:**
- Visual verification after UI changes
- Console error checking (React errors, failed requests)
- Mobile/responsive layout testing
- User flow testing (login → input → playback → controls)
- Edge case verification without manual testing

**⚠️ CONTEXT WARNING — Large Snapshots:**
Action tools (click, fill, hover, etc.) automatically return full page snapshots. On complex documents this can be **30k+ tokens per interaction** — enough to consume most remaining context in one call.

**Before any DevTools interaction:**
1. **Create your own small test document** — don't use pre-existing documents in the sidebar, they're often huge (real webpages, long docs). Type a few lines of test content yourself.
2. **Sync task file first if context < 50%** — write current findings and next steps before the snapshot might consume remaining context
3. **Prefer screenshots for visual checks** — `take_screenshot` is much smaller than snapshots

Or even better: Use sub-agents that use devtools to debug for you!!!

**Exceptions:**
- If debugging a specific bug on a known large document, the large snapshot is unavoidable — just be handoff-ready first.
- For many bugs, screenshots lack precision — DevTools snapshots let you inspect element UIDs, exact positioning, and DOM structure. When you need that accuracy, the snapshot cost is worth it.

**If MCP won't connect:** Ask the user to close Chrome so MCP can launch a fresh instance.

**CSS debugging pattern:** When a style isn't applying, don't keep trying fixes at the same DOM level. Immediately trace upward:
```
element (Xpx) → parent (Ypx) → grandparent (Zpx) → ...
```
Find which ancestor is the constraint, fix there. Flex containers especially: children don't auto-stretch width in flex-row parents without `w-full`.

## CSS Theming & Dark Mode

Light mode + multiple dark themes. All colors defined as oklch CSS variables in `frontend/src/index.css`. Vite inlines `frontend/src/boot.ts` ahead of the stylesheet's link, which puts the reader's theme on before the first paint.

- **`useSettings` hook** (`frontend/src/hooks/useSettings.tsx`) — persists theme and other user preferences to localStorage with cross-tab sync.
- **Custom theme** — a `Scheme` in the code, where `Theme` is light, dark or system. `lib/scheme.ts` reads one out of pasted text; `yapit/gateway/scheme.py` is the same reader on the server, and `tests/fixtures/scheme_readings.json` holds the two together, so a change to one goes into all three.
  `useAccountScheme` (`frontend/src/hooks/useAccountScheme.tsx`) keeps the browser's custom theme and the account's (`/v1/users/me/theme`) the same; `lib/accountScheme.ts` decides which one gives way.
  It asks the server at load and at focus, and every few seconds while its box in the settings is open or once it was used in this visit, so a theme sent from a terminal shows beside it.

Check `index.css` for existing color variables before adding new colors. Prefer theme variables over hardcoded Tailwind classes.

**Gotcha — `text-primary` in dark mode:** Changes from green to gray between modes. Use `--accent-success` for text that should stay green in both modes.

**Gotcha — dark theme contrast:** Test switch thumbs, audio highlights, and borders in all dark themes. `--muted` controls progress bar cached/pending distinction.

## Scroll Handling

**Window scrolls, not the article:** The flex layout doesn't constrain article height, so `window` scrolls — listen there, not on container refs.

**Smooth scroll needs 800ms+ cooldown:** `scrollIntoView({ behavior: "smooth" })` fires scroll events for 300-500ms. Short timeouts cause false "user scroll" detection.

Gotcha: effect cascades and timer races when smooth scroll overlaps with user scroll detection. The 800ms cooldown accounts for 300-500ms of scroll events from `scrollIntoView`.

## Keyboard & Media Controls

Keyboard shortcuts are registered in two places:
- **Global** (`frontend/src/components/ui/sidebar.tsx`) — sidebar toggle (`Ctrl+b` or bare `s`), works on any page
- **PlaybackPage** (`frontend/src/pages/PlaybackPage.tsx`) — playback controls: hjkl/arrows (skip/speed), space (play/pause), `+`/`-` (volume), `m` (mute), `o` (outliner), `r` (back to reading), `?` (help)

Both handlers suppress shortcuts when focus is in INPUT/TEXTAREA/SELECT or any `contentEditable` element (document title uses `contentEditable` on an `<h1>`).

**MediaSession API** handles headphone/media key controls and OS media notifications (lock screen, dynamic island, notification shade).

Three layers in `PlaybackPage.tsx`:
1. **Action handlers** — play/pause/nexttrack/previoustrack/seekforward/seekbackward
2. **Metadata** — document title, "Yapit" artist, app icon artwork (`/icon-192.png`, `/icon-512.png`)
3. **Position state** — `setPositionState()` syncs progress bar + playback rate to OS controls

**AudioContext suspension recovery** (`usePlaybackEngine.ts`): Listens for `audioContext.onstatechange`. If the browser suspends the context while engine is active (mobile app switch, phone call), auto-attempts `resume()`. Diagnostic logging included.

**Gotcha — Firefox Android:** Exposes MediaSession API but doesn't wire it to Android's OS media controls (Fenix uses its own media component). API calls succeed silently but nothing shows. Known Mozilla bug since Firefox 82, unfixed as of 2026-02.

Wrap action handlers in try/catch per MDN recommendation since unsupported actions throw.

**Gotcha — stale closures in keyboard handlers:** The `handleKeyDown` useEffect has a stable dependency array for performance. Context-provided functions (like `sidebar.toggleSidebar`, `outliner.toggleOutliner`) change identity on re-renders, so they must be accessed via refs, not captured directly in the closure. Without refs, the handler captures the initial function and toggle only works one direction.

## Command Palette

`frontend/src/components/commandPalette.tsx` — Cmd+K opens a fuzzy-search document picker (uses cmdk/shadcn Command component). Handles duplicate document titles gracefully. Registered in `SidebarLayout.tsx`.

## Bionic Reading

Toggle in settings. Bolds the first ~50% of each word (medium intensity, level 3) using a lookup table reverse-engineered from the Bionic Reading API (via text-vide, MIT). Applied in `InlineContentRenderer` — transforms text nodes, leaves code/math/images untouched. Hyphens split into separate words, pure numbers left unbolded.

## Footnote Hover Previews

`frontend/src/components/footnoteContext.ts` — React context bridges footnote definition data to inline refs. `FootnoteRefContent` in `inlineContent.tsx` renders a Radix HoverCard showing the full footnote content on hover.

## Voice Picker

`frontend/src/components/voicePicker.tsx` — Bottom sheet on mobile, popover on desktop.

The premium model tab is **dynamic** — driven by `/v1/models` API response. `usePremiumModel` hook fetches non-Kokoro models. If one exists (e.g. OpenAI-compatible TTS for self-hosters), it shows as a second tab with a flat voice list. Models without a configured backend are deactivated and hidden.

Saved voice selections are validated against available models on load — if the saved model is no longer active, auto-switches to Kokoro.

## Client-Side Hash Navigation

React Router client-side navigation doesn't trigger browser hash scroll. Pages that receive hash links (e.g., `/tips#billing`) need a `useEffect` watching `useLocation().hash` to scroll after mount. See `TipsPage.tsx` for the pattern.

## React Compiler

Enabled via `babel-plugin-react-compiler`. Auto-memoizes components/values — no need for manual `useMemo`/`useCallback` in most cases.

- ESLint rule `react-compiler/react-compiler` catches violations at lint time
- Opt out specific components with `"use no memo"` directive at function start
- Don't write to refs during render — move to `useEffect`

**Gotcha — shadcn/ui components:**
Some shadcn components assume Next.js SSR patterns. Example: sidebar cookie was write-only (SSR would read it server-side). In our SPA, we added client-side cookie reading on init.
