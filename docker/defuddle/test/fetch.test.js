// The gateway's fetch of a reader's link: the service is the one that reaches the site, and passes the bytes on;
// a web page's bytes come back to it for their extraction.
import { after, test } from "node:test";
import assert from "node:assert/strict";
import { ARTICLE, FETCH, RENDERED, SHELL, html, redirect, stubWeb, text } from "./stub-web.js";

const PDF = Buffer.from("%PDF-1.7\n" + "a page of the paper\n".repeat(500));

let release;
const released = new Promise((resolve) => (release = resolve));
let endlessClosed;
const endlessClose = new Promise((resolve) => (endlessClosed = resolve));

const web = await stubWeb((req, res) => {
	if (req.url === "/robots.txt") return text(res, "");
	if (req.url === "/paper.pdf") {
		res.writeHead(200, { "Content-Type": "application/pdf" });
		return res.end(PDF);
	}
	if (req.url === "/held.pdf") {
		res.writeHead(200, { "Content-Type": "application/pdf" });
		res.write(PDF);
		return released.then(() => res.end());
	}
	if (req.url === "/endless.pdf") {
		res.writeHead(200, { "Content-Type": "application/pdf" });
		res.on("close", endlessClosed);
		const more = () => {
			while (!res.destroyed && res.write(PDF));
			if (!res.destroyed) res.once("drain", more);
		};
		return more();
	}
	if (req.url === "/huge.pdf") {
		res.writeHead(200, { "Content-Type": "application/pdf", "Content-Length": 2000 });
		return res.end("x".repeat(2000));
	}
	if (req.url === "/missing") return html(res, SHELL, 404);
	if (req.url === "/app/route") return html(res, RENDERED, 404);
	if (req.url === "/old-post")
		return html(res, `<!doctype html><title>Not found</title><article><h1>Page not found</h1><p>${"This post has moved or never existed; try the archive. ".repeat(4)}</p></article>`, 404);
	if (req.url === "/gone-labelled-a-page.pdf") return html(res, PDF, 404);
	if (req.url === "/missing.pdf") {
		res.writeHead(404, { "Content-Type": "application/pdf" });
		return res.end("gone");
	}
	if (req.url === "/challenged") return html(res, "<title>Just a moment...</title>", 403, { "cf-mitigated": "challenge" });
	if (req.url === "/app") return html(res, RENDERED);
	if (req.url === "/scripted") return html(res, SHELL.replace("</body>", `<script src="/draw.js"></script></body>`));
	if (req.url === "/draw.js") {
		res.writeHead(200, { "Content-Type": "text/javascript" });
		return res.end(RENDERED.match(/<script>([\s\S]*)<\/script>/)[1]);
	}
	if (req.url === "/article") return html(res, ARTICLE);
	if (req.url === "/moved") return redirect(res, "/paper.pdf");
	if (req.url === "/long") return html(res, `<p>${"a long page ".repeat(2_000_000)}</p>`);
	if (req.url.startsWith("/loop")) return redirect(res, `/loop${Number(req.url.slice(5) || 0) + 1}`);
	if (req.url === "/reset") return req.socket.destroy();
	html(res, "<p>ok</p>");
});
const service = await web.start();
after(() => service.close());

const fetchLink = (url, maxBytes) => service.post("/fetch", maxBytes ? { url, max_bytes: maxBytes } : FETCH(url));
const requestsTo = (host) => web.requests.filter((r) => r.host === host).map((r) => r.path);

test("a linked PDF reaches the gateway as the site sent it, under its content type", async () => {
	const response = await service.send("/fetch", FETCH("http://papers.test/paper.pdf"));
	assert.equal(response.status, 200);
	assert.equal(response.headers.get("content-type"), "application/pdf");
	assert.deepEqual(Buffer.from(await response.arrayBuffer()), PDF);
});

test("a download reaches the gateway as it arrives, before the site has sent all of it", { timeout: 10_000 }, async () => {
	const response = await service.send("/fetch", FETCH("http://papers.test/held.pdf"));
	const reader = response.body.getReader();
	const first = await reader.read();
	assert.ok(first.value.length > 0);
	release();
	while (!(await reader.read()).done);
});

test("a download the gateway stops reading is stopped at the site", { timeout: 10_000 }, async () => {
	const response = await service.send("/fetch", FETCH("http://papers.test/endless.pdf"));
	const reader = response.body.getReader();
	await reader.read();
	await reader.cancel();
	await endlessClose;
});

test("a body its Content-Length puts over the cap is refused with the reader's message", async () => {
	const response = await fetchLink("http://papers.test/huge.pdf", 1000);
	assert.equal(response.status, 413);
	assert.equal(response.body.error, "File too large: 2000 bytes exceeds maximum of 1000 bytes");
});

test("a web page that answers 404 is passed on with its status, for its extraction to judge", async () => {
	const response = await service.send("/fetch", FETCH("http://blog.test/old-post"));
	assert.equal(response.status, 200);
	assert.equal(response.headers.get("yapit-status"), "404");
	assert.match(await response.text(), /This post has moved/);
});

test("an app shell its server answers 404 for, whose script draws the page, is extracted in Chromium", async () => {
	const response = await service.extractLink("http://spa.test/app/route");
	assert.equal(response.status, 200);
	assert.equal(response.body.extraction_method, "playwright");
	assert.match(response.body.markdown, /Ringstrasse/);
});

test("a 404 page whose server wrote its text reads as the 404 it is", async () => {
	const response = await service.extractLink("http://blog.test/old-post");
	assert.equal(response.status, 422);
	assert.deepEqual(response.body, { error: "Page not found - check the URL" });
});

test("a 404 app shell that draws nothing reads as the 404 it is", async () => {
	const response = await service.extractLink("http://spa.test/missing");
	assert.equal(response.status, 422);
	assert.deepEqual(response.body, { error: "Page not found - check the URL" });
});

test("an HTTP error is worded for the reader and carries the site's status, a 404 PDF labelled as a web page included", async () => {
	for (const path of ["/missing.pdf", "/gone-labelled-a-page.pdf"]) {
		const response = await fetchLink(`http://papers.test${path}`);
		assert.equal(response.status, 422);
		assert.deepEqual(response.body, { error: "Page not found - check the URL", fetch_error: "http_status", status: 404 });
	}
});

test("a Cloudflare challenge is reported as the site's bot protection blocking yapit", async () => {
	const response = await fetchLink("http://papers.test/challenged");
	assert.equal(response.status, 422);
	assert.match(response.body.error, /bot protection/);
	assert.equal(response.body.fetch_error, undefined);
	assert.equal(web.requestsFor("/challenged").length, 1);
});

test("a static page's site sees robots.txt and the page, once each", async () => {
	const response = await service.extractLink("http://static.test/article");
	assert.equal(response.body.extraction_method, "static");
	assert.deepEqual(requestsTo("static.test"), ["/robots.txt", "/article"]);
});

test("a page Chromium renders is served its fetched bytes: its site sees robots.txt, the page once, and what the page loads", async () => {
	const response = await service.extractLink("http://chromium.test/scripted");
	assert.equal(response.body.extraction_method, "playwright");
	assert.match(response.body.markdown, /Ringstrasse/);
	assert.equal(response.body.title, "App");
	assert.deepEqual(requestsTo("chromium.test"), ["/robots.txt", "/scripted", "/draw.js"]);
});

test("a page is held to a cap of its own, below the download's", async () => {
	const response = await service.extractLink("http://spa.test/long");
	assert.equal(response.status, 413);
	assert.match(response.body.error, /^File too large: downloaded \d+ bytes exceeds maximum of 20971520 bytes$/);
});

test("the URL after redirects comes back with the body, for the page's extraction", async () => {
	const response = await service.send("/fetch", FETCH("http://papers.test/moved"));
	assert.equal(response.headers.get("yapit-url"), "http://papers.test/paper.pdf");
	assert.equal(response.headers.get("yapit-status"), "200");
	await response.arrayBuffer();
});

test("a link that keeps redirecting is refused as too many redirects", async () => {
	const response = await fetchLink("http://papers.test/loop");
	assert.equal(response.status, 422);
	assert.equal(response.body.error, "Too many redirects");
});

test("a site that drops the connection reads as a link that cannot be reached", async () => {
	const response = await fetchLink("http://papers.test/reset");
	assert.equal(response.status, 422);
	assert.equal(response.body.error, "Unable to reach URL - check it's correct and accessible");
	assert.equal(response.body.fetch_error, "request_error");
	assert.equal(response.body.status, 0);
});
