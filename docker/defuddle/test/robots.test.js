import { after, test } from "node:test";
import assert from "node:assert/strict";
import { ARTICLE, RENDERED, SHELL, html, redirect, stubWeb, text } from "./stub-web.js";

// Each case is its own host, with its own robots.txt.
const ROBOTS = {
	"allows-yapit.test": "User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n",
	"refuses-yapit.test": "User-agent: *\nAllow: /\n\nUser-agent: Yapit\nDisallow: /\n",
	"refuses-all.test": "User-agent: *\nDisallow: /\n",
	"spa.test": "User-agent: *\nDisallow: /private\n",
};

const FRAMED = `<!doctype html><title>Framed</title><iframe src="/frame-a"></iframe><iframe src="/frame-b"></iframe>`;
const FRAMES_PRIVATE = SHELL.replace("</body>", `<iframe src="/private"></iframe><iframe src="/frame-moved"></iframe></body>`);

const web = await stubWeb((req, res) => {
	const host = req.headers.host.split(":")[0];
	if (req.url === "/robots.txt") {
		if (host === "missing.test") return text(res, "not found", 404);
		if (host === "down.test") return text(res, "unavailable", 503);
		if (host === "busy.test") return text(res, "slow down", 429);
		return text(res, ROBOTS[host] ?? "");
	}
	if (req.url === "/old") return redirect(res, "/private");
	if (req.url === "/frames-private") return html(res, FRAMES_PRIVATE);
	if (req.url === "/frame-moved") return redirect(res, "/private");
	if (req.url === "/app") return html(res, RENDERED);
	if (req.url === "/framed-moved") return redirect(res, "/framed");
	if (req.url === "/framed") return html(res, FRAMED);
	html(res, ARTICLE);
});
const service = await web.start();
after(() => service.close());

const extract = (url) => service.extractLink(url);

function assertRefusedByRobots(response) {
	assert.equal(response.status, 422);
	assert.match(response.body.error, /robots\.txt/);
}

test("a page robots.txt allows yapit is extracted, though it refuses another bot", async () => {
	const response = await extract("http://allows-yapit.test/page");
	assert.equal(response.status, 200);
	assert.match(response.body.markdown, /Ringstrasse/);
});

test("a page robots.txt disallows for yapit is refused without being requested", async () => {
	assertRefusedByRobots(await extract("http://refuses-yapit.test/article"));
	assert.equal(web.requestsFor("/article").length, 0);
});

test("a site whose robots.txt disallows everyone is refused", async () => {
	assertRefusedByRobots(await extract("http://refuses-all.test/page"));
	assert.equal(web.requests.filter((r) => r.host === "refuses-all.test" && r.path !== "/robots.txt").length, 0);
});

test("a site with no robots.txt is fetched", async () => {
	const response = await extract("http://missing.test/page");
	assert.equal(response.status, 200);
	assert.match(response.body.markdown, /Prater/);
});

test("a site whose robots.txt cannot be read is refused", async () => {
	assertRefusedByRobots(await extract("http://down.test/page"));
	assert.equal(web.requests.filter((r) => r.host === "down.test" && r.path === "/page").length, 0);
});

test("a site whose robots.txt answers 429 is refused", async () => {
	assertRefusedByRobots(await extract("http://busy.test/page"));
	assert.equal(web.requests.filter((r) => r.host === "busy.test" && r.path === "/page").length, 0);
});

test("a site that does not answer at all reads as a link that cannot be reached, not as robots.txt", async () => {
	const response = await extract("https://gone.test/page");
	assert.equal(response.status, 422);
	assert.match(response.body.error, /Unable to reach URL/);
	assert.equal(web.requests.filter((r) => r.host === "gone.test" && r.path === "/page").length, 0);
});

test("a redirect into a disallowed path is refused before the request to it", async () => {
	assertRefusedByRobots(await extract("http://spa.test/old"));
	assert.equal(web.requestsFor("/private").length, 0);
});

test("a document Chromium is led to, a path robots.txt disallows, is never requested, nor redirected to", async () => {
	const response = await extract("http://spa.test/frames-private");
	assert.equal(response.body.extraction_method, "playwright");
	assert.equal(web.requestsFor("/frame-moved").length, 1);
	assert.equal(web.requestsFor("/private").length, 0);
});

test("the fetch reads a site's robots.txt once across its redirect, and the extraction once across Chromium's frames", async () => {
	await extract("http://framed.test/framed-moved");
	const seen = web.requests.filter((r) => r.host === "framed.test");
	for (const path of ["/framed", "/frame-a", "/frame-b"]) assert.ok(seen.some((r) => r.path === path), `Chromium requested ${path}`);
	assert.equal(seen.filter((r) => r.path === "/robots.txt").length, 2);
});

test("without a key, every request goes out unsigned", async () => {
	const response = await extract("http://unsigned.test/framed-moved");
	assert.equal(response.body.extraction_method, "playwright");
	const seen = web.requests.filter((r) => r.host === "unsigned.test");
	for (const r of seen) assert.equal(r.headers["signature"] ?? r.headers["signature-input"] ?? r.headers["signature-agent"], undefined);
});
