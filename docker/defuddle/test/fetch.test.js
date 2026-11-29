// The gateway's fetch of a reader's link: the service is the one that reaches the site, and passes the bytes on.
import { after, test } from "node:test";
import assert from "node:assert/strict";
import { FETCH, RENDERED, SHELL, html, redirect, stubWeb, text } from "./stub-web.js";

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
	if (req.url === "/labelled-a-page.pdf") return html(res, PDF);
	if (req.url === "/missing.pdf") {
		res.writeHead(404, { "Content-Type": "application/pdf" });
		return res.end("gone");
	}
	if (req.url === "/challenged") return html(res, "<title>Just a moment...</title>", 403, { "cf-mitigated": "challenge" });
	if (req.url === "/app") return html(res, RENDERED);
	if (req.url === "/long") return html(res, `<p>${"a long page ".repeat(2_000_000)}</p>`);
	if (req.url.startsWith("/loop")) return redirect(res, `/loop${Number(req.url.slice(5) || 0) + 1}`);
	if (req.url === "/reset") return req.socket.destroy();
	html(res, "<p>ok</p>");
});
const service = await web.start();
after(() => service.close());

const fetchLink = (url, maxBytes) => service.post("/fetch", maxBytes ? { url, max_bytes: maxBytes } : FETCH(url));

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

test("an app shell its server answers 404 for, whose script draws the page, comes back extracted", async () => {
	const response = await service.send("/fetch", FETCH("http://spa.test/app/route"));
	assert.equal(response.status, 200);
	const page = await response.json();
	assert.equal(page.extraction_method, "playwright");
	assert.match(page.markdown, /Ringstrasse/);
});

test("a 404 page whose server wrote its text reads as the 404 it is", async () => {
	const response = await fetchLink("http://blog.test/old-post");
	assert.equal(response.status, 422);
	assert.deepEqual(response.body, { error: "Page not found - check the URL", fetch_error: "http_status", status: 404 });
});

test("a PDF a site labels as a web page reaches the gateway as its bytes", async () => {
	const response = await service.send("/fetch", FETCH("http://papers.test/labelled-a-page.pdf"));
	assert.equal(response.status, 200);
	assert.equal(response.headers.get("yapit-fetched"), null);
	assert.deepEqual(Buffer.from(await response.arrayBuffer()), PDF);
});

test("an HTTP error is worded for the reader and carries the site's status, for a page that draws nothing as for a file", async () => {
	for (const path of ["/missing", "/missing.pdf"]) {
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

test("a web page comes back extracted, its bytes requested once though Chromium renders it", async () => {
	const response = await service.send("/fetch", FETCH("http://spa.test/app"));
	assert.equal(response.headers.get("yapit-fetched"), "page");
	const page = await response.json();
	assert.equal(page.extraction_method, "playwright");
	assert.match(page.markdown, /Ringstrasse/);
	assert.equal(page.title, "App");
	assert.equal(page.content_type, "text/html; charset=utf-8");
	assert.equal(page.size_bytes, Buffer.byteLength(RENDERED));
	assert.ok(page.fetch_ms >= 0);
	assert.equal(web.requests.filter((r) => r.host === "spa.test" && r.path === "/app").length, 1);
});

test("a page is held to a cap of its own, below the download's", async () => {
	const response = await fetchLink("http://spa.test/long");
	assert.equal(response.status, 413);
	assert.match(response.body.error, /^File too large: downloaded \d+ bytes exceeds maximum of 20971520 bytes$/);
});

test("a page whose body passes the download's cap is refused with the reader's message", async () => {
	const response = await fetchLink("http://spa.test/app", 100);
	assert.equal(response.status, 413);
	assert.match(response.body.error, /^File too large: downloaded \d+ bytes exceeds maximum of 100 bytes$/);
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
