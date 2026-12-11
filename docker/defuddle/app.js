/**
 * Defuddle extraction service, and yapit's one fetcher of a reader's link.
 *
 * `POST /fetch` requests the link once and streams its body back to the gateway as it arrives. `POST
 * /extract-fetched` extracts a web page from those bytes, sent back: static linkedom first, then Chromium, its
 * document served from the same bytes, for JS-rendered SPAs where the HTML is an empty shell and for pages whose
 * static extraction holds an inline SVG, since only a browser sees the stylesheet that styles it.
 */

import http from "node:http";
import { readFileSync } from "node:fs";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { fileURLToPath } from "node:url";
import { Defuddle } from "defuddle/node";
import { chromium } from "playwright";
import { inlineSvgStyles, snapshotCanvases } from "./svg-styles.js";
import { loadsTexRenderer, parseHTML, toMarkdown } from "./markdown.js";
import {
	SITE_UNREACHABLE,
	USER_AGENT,
	Refusal,
	TooLarge,
	assertNotChallenged,
	createFetcher,
	httpErrorMessage,
	readCapped,
} from "./fetcher.js";

const PROXY_URL = process.env.PROXY_URL;
if (!PROXY_URL) throw new Error("PROXY_URL is required (e.g. http://smokescreen:4750)");

const SIGNER_URL = process.env.SIGNER_URL;
if (!SIGNER_URL) throw new Error("SIGNER_URL is required (e.g. http://gateway:8002/sign)");

const PORT = 8001;
const MAX_CONCURRENT_BROWSER = 50;
const EXTRACTION_TIMEOUT_MS = 30_000;
// A page is held whole, as a string and a DOM, so it has a cap of its own below the download's.
const MAX_PAGE_SIZE = 20 * 1024 * 1024;
const PAGE_TYPES = ["text/html", "application/xhtml+xml"];
const PDF_MAGIC = Buffer.from("%PDF");
const BOT_UA = USER_AGENT + " bot";
const BOT_UA_DOMAINS = ["github.com"];
const LOAD_WAIT_MS = 5_000;
// The share of the static extraction's words the styled one has to keep to replace it.
const STYLED_MIN_WORD_SHARE = 0.9;

const fetcher = createFetcher(PROXY_URL, SIGNER_URL);
const bundle = readFileSync("defuddle_bundle.js", "utf-8");

class CapacityError extends Error {
	constructor() {
		super("Service at capacity");
	}
}

let browser = null;
let browserLaunchPromise = null;
let browserSlots = MAX_CONCURRENT_BROWSER;

// --- Static extraction (linkedom + defuddle) ---

async function extractStatic(html, url) {
	const doc = parseHTML(html, url);
	const texRenderer = loadsTexRenderer(doc);
	const result = await Defuddle(doc, url);
	return {
		markdown: toMarkdown(result.content || "", url, { texRenderer }),
		title: result.title || null,
		wordCount: result.wordCount || 0,
	};
}

function hasInlineSvg(markdown) {
	return /<svg[\s>]/i.test(markdown);
}

// --- Playwright extraction (browser rendering + defuddle bundle) ---

async function getBrowser() {
	if (browser?.isConnected()) return browser;
	if (browserLaunchPromise) return browserLaunchPromise;

	browserLaunchPromise = chromium
		.launch({ headless: true, args: ["--disable-dev-shm-usage"] })
		.then((b) => {
			browser = b;
			browserLaunchPromise = null;
			console.log("Chromium started");
			return b;
		})
		.catch((e) => {
			browserLaunchPromise = null;
			throw e;
		});
	return browserLaunchPromise;
}

/** `page` is the fetched document: Chromium is served its bytes, and requests only what they lead to. */
async function extractPlaywright(call, page, timeoutMs) {
	const b = await getBrowser();
	// Reduced motion: pages that honour it draw their figures in their final state.
	const context = await b.newContext({ proxy: { server: PROXY_URL }, userAgent: USER_AGENT, reducedMotion: "reduce" });
	await context.addInitScript(bundle);

	// Chromium follows a redirect without asking the route again, so each navigation it makes past the
	// fetched document (a frame, a script's) is fetched here, checked, and refused where it redirects.
	await context.route("**", async (route) => {
		const request = route.request();
		if (!request.isNavigationRequest()) return route.continue();
		if (request.frame().parentFrame() === null && sameDocument(request.url(), page.url)) {
			return route.fulfill({ contentType: page.contentType, body: page.body });
		}
		try {
			await call.assertAllowed(request.url());
		} catch {
			return route.abort("blockedbyclient");
		}
		const response = await route.fetch({
			headers: { ...request.headers(), ...(await fetcher.signatureHeaders(request.url())) },
			maxRedirects: 0,
		});
		if (response.status() >= 300 && response.status() < 400 && response.headers().location) return route.abort("aborted");
		return route.fulfill({ response });
	});
	const tab = await context.newPage();

	try {
		await tab.goto(page.url, { waitUntil: "domcontentloaded", timeout: timeoutMs });
		await tab.waitForLoadState("load", { timeout: Math.min(LOAD_WAIT_MS, timeoutMs) }).catch(() => {});
		await tab.evaluate(snapshotCanvases);
		await tab.evaluate(inlineSvgStyles);
		const texRenderer = await tab.evaluate(loadsTexRenderer);
		const result = await tab.evaluate(async (u) => {
			const r = await new Defuddle(document, { url: u }).parseAsync();
			return { content: r.content || "", title: r.title || null, wordCount: r.wordCount || 0 };
		}, page.url);
		return { markdown: toMarkdown(result.content, page.url, { texRenderer }), title: result.title, wordCount: result.wordCount };
	} finally {
		await tab.close();
		await context.close();
	}
}

function sameDocument(a, b) {
	const [x, y] = [new URL(a), new URL(b)];
	x.hash = y.hash = "";
	return x.href === y.href;
}

// --- Cascade: static → Playwright ---

function getInitialUA(url) {
	try {
		const hostname = new URL(url).hostname;
		if (BOT_UA_DOMAINS.some((d) => hostname === d || hostname.endsWith("." + d)))
			return BOT_UA;
	} catch {}
	return USER_AGENT;
}

/** null where a `shellOnly` page's static pass finds text: it was no app shell. */
async function extract(call, page) {
	const t0 = performance.now();
	const remaining = () => Math.max(0, EXTRACTION_TIMEOUT_MS - (performance.now() - t0));

	try {
		const result = await extractStatic(new TextDecoder().decode(page.body), page.url);
		if (result.wordCount > 0) {
			if (page.shellOnly) return null;
			const method = page.userAgent === BOT_UA ? "static-bot" : "static";
			if (hasInlineSvg(result.markdown)) {
				const styled = await extractStyled(call, page, result, remaining());
				if (styled) {
					log("playwright-styled", page.url, t0, styled);
					return { markdown: styled.markdown, title: styled.title, extraction_method: "playwright-styled" };
				}
			}
			log(method, page.url, t0, result);
			return { markdown: result.markdown, title: result.title, extraction_method: method };
		}
	} catch (e) {
		console.log(`Static failed for ${page.url}: ${e.message}`);
	}

	if (browserSlots <= 0) {
		console.warn(`Playwright at capacity (${MAX_CONCURRENT_BROWSER}), rejecting ${page.url}`);
		throw new CapacityError();
	}

	browserSlots--;
	try {
		const result = await extractPlaywright(call, page, remaining());
		log("playwright", page.url, t0, result);
		return { ...result, extraction_method: "playwright" };
	} catch (e) {
		console.error(`Playwright failed for ${page.url}: ${e.message}`);
		return { markdown: "", title: null, extraction_method: "playwright-error" };
	} finally {
		browserSlots++;
	}
}

/** The page as a browser draws it, where that keeps the static extraction's text; else null. */
async function extractStyled(call, page, staticResult, timeoutMs) {
	if (browserSlots <= 0 || timeoutMs < 1000) return null;
	browserSlots--;
	try {
		const result = await extractPlaywright(call, page, timeoutMs);
		return result.wordCount >= staticResult.wordCount * STYLED_MIN_WORD_SHARE ? result : null;
	} catch (e) {
		console.log(`Styled extraction failed for ${page.url}: ${e.message}`);
		return null;
	} finally {
		browserSlots++;
	}
}

function log(method, url, t0, result) {
	const ms = Math.round(performance.now() - t0);
	console.log(`${method}: ${url} ${ms}ms (${result.markdown.length} chars)`);
}

// --- The gateway's fetch of a reader's link, and its extraction ---

/**
 * Answers the site's body as it arrives, under the site's content type, with the URL after redirects in
 * `Yapit-Url` and the site's status in `Yapit-Status`. Where it cannot, answers 422 (413 for a body over
 * `maxBytes`) with `error` for the reader, and `fetch_error` with the site's `status` (0 for none) where the site
 * failed rather than yapit refusing.
 */
async function fetchLink(res, url, maxBytes) {
	const call = fetcher.forCall();
	const unreachable = (e) => {
		console.log(`Fetch failed for ${url}: ${e.cause?.message ?? e.message}`);
		respond(res, 422, { error: SITE_UNREACHABLE, fetch_error: "request_error", status: 0, detail: e.cause?.message ?? e.message });
	};
	let response;
	try {
		({ response, url } = await call.send(url, { userAgent: getInitialUA(url), accept: "*/*" }));
	} catch (e) {
		if (e instanceof Refusal) return respond(res, 422, { error: e.message });
		return unreachable(e);
	}
	try {
		assertNotChallenged(response.headers.get("cf-mitigated"));
	} catch (e) {
		await response.body?.cancel();
		return respond(res, 422, { error: e.message });
	}
	const contentType = response.headers.get("content-type");
	let body = response.body;
	// An app shell's server can answer 404 on a route its script then draws, so a web page that answers 404 is
	// passed on, for its extraction to tell a shell from the 404 it says. A PDF labelled as a web page is no page.
	let notFoundPage = false;
	if (response.status === 404 && PAGE_TYPES.some((type) => contentType?.includes(type)) && body) {
		let first;
		try {
			({ first, body } = await peek(body));
		} catch (e) {
			return unreachable(e);
		}
		notFoundPage = !Buffer.from(first).subarray(0, 4).equals(PDF_MAGIC);
	}
	if (!response.ok && !notFoundPage) {
		await body?.cancel();
		return respond(res, 422, { error: httpErrorMessage(response.status), fetch_error: "http_status", status: response.status });
	}
	const length = Number(response.headers.get("content-length"));
	if (length > maxBytes) {
		await body?.cancel();
		return respond(res, 413, { error: `File too large: ${length} bytes exceeds maximum of ${maxBytes} bytes` });
	}

	res.writeHead(200, { ...(contentType && { "Content-Type": contentType }), "Yapit-Url": url, "Yapit-Status": response.status });
	if (!body) return res.end();
	// A gateway that stops reading, at its cap or by failing, cancels the download; a site that stops sending
	// cuts the response short, which the gateway reads as a link it could not reach.
	await pipeline(Readable.fromWeb(body), res).catch((e) => console.log(`Fetch of ${url} cut short: ${e.message}`));
}

/**
 * Extracts a web page `/fetch` answered, its body sent back under the headers it came with. Answers JSON, or 413
 * for a page over its cap, 422 with `error` for the reader where a page that answered 404 is no app shell, and 503
 * with Chromium at capacity.
 */
async function extractFetched(req, res) {
	const url = req.headers["yapit-url"];
	const shellOnly = req.headers["yapit-status"] === "404";
	let body;
	try {
		body = await readCapped(req, MAX_PAGE_SIZE);
	} catch (e) {
		// The rest of the body is left unread, so the connection cannot carry another request.
		if (e instanceof TooLarge)
			return respond(res, 413, { error: `File too large: downloaded ${e.size} bytes exceeds maximum of ${MAX_PAGE_SIZE} bytes` }, { Connection: "close" });
		throw e;
	}
	let result;
	try {
		result = await extract(fetcher.forCall(), { url, userAgent: getInitialUA(url), contentType: req.headers["content-type"], body, shellOnly });
	} catch (e) {
		if (e instanceof CapacityError) return respond(res, 503, { error: "Service at capacity, try again shortly" });
		throw e;
	}
	if (shellOnly && !result?.markdown.trim()) return respond(res, 422, { error: httpErrorMessage(404) });
	respond(res, 200, result);
}

/** The body's first chunk, and the body whole again, that chunk included. */
async function peek(body) {
	const reader = body.getReader();
	const { value: first = new Uint8Array(), done } = await reader.read();
	const whole = new ReadableStream({
		start(controller) {
			if (first.length) controller.enqueue(first);
			if (done) controller.close();
		},
		async pull(controller) {
			const { value, done } = await reader.read();
			if (done) controller.close();
			else controller.enqueue(value);
		},
		cancel: (reason) => reader.cancel(reason),
	});
	return { first, body: whole };
}

// --- HTTP server ---

function respond(res, status, body, headers = {}) {
	res.writeHead(status, { "Content-Type": "application/json", ...headers });
	res.end(JSON.stringify(body));
}

async function readJson(req, res) {
	let body = "";
	for await (const chunk of req) body += chunk;
	try {
		return JSON.parse(body);
	} catch {
		respond(res, 400, { error: "invalid JSON" });
		return null;
	}
}

async function handleRequest(req, res) {
	if (req.method === "GET" && req.url === "/health") {
		try {
			const b = await getBrowser();
			if (!b.isConnected()) throw new Error("disconnected");
			respond(res, 200, { status: "ok" });
		} catch (e) {
			respond(res, 503, { status: "error", detail: e.message });
		}
		return;
	}

	if (req.method === "POST" && req.url === "/fetch") {
		const parsed = await readJson(req, res);
		if (!parsed) return;
		await fetchLink(res, parsed.url, parsed.max_bytes);
		return;
	}

	if (req.method === "POST" && req.url === "/extract-fetched") {
		await extractFetched(req, res);
		return;
	}

	// Uploaded HTML: `url`, where given, is where it came from, and nothing is fetched.
	if (req.method === "POST" && req.url === "/extract") {
		const parsed = await readJson(req, res);
		if (!parsed) return;
		const { url, html } = parsed;
		if (!html) {
			respond(res, 400, { error: "html required" });
			return;
		}
		try {
			const t0 = performance.now();
			const r = await extractStatic(html, url || "");
			const result = { markdown: r.markdown, title: r.title, extraction_method: "html-direct" };
			console.log(`html-direct: ${url || "(uploaded)"} ${Math.round(performance.now() - t0)}ms (${result.markdown.length} chars)`);
			respond(res, 200, result);
		} catch (e) {
			console.error(`Unhandled error for ${url || "(uploaded)"}: ${e.message}`);
			respond(res, 500, { error: e.message });
		}
		return;
	}

	res.writeHead(404);
	res.end();
}

export const server = http.createServer(handleRequest);

export async function closeBrowser() {
	await browser?.close();
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
	await getBrowser();
	server.listen(PORT, () => console.log(`Defuddle service ready on :${PORT}`));
}
