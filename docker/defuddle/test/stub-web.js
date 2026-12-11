/**
 * A stand-in for the web and for smokescreen: every host the service asks the proxy for
 * is answered by one handler, which sees the host in the request's Host header, except
 * gone.test, which the proxy cannot reach.
 * `start()` then imports the service against that proxy and serves it on a free port.
 */

import http from "node:http";
import net from "node:net";

/**
 * With `signs`, the stand-in for the gateway's signer answers headers that name the authority it was
 * asked for, so a test can tell which request carried whose signature; without, it answers none, as a
 * gateway with no key does.
 */
export async function stubWeb(handler, { signs = false } = {}) {
	const signer = http.createServer(async (req, res) => {
		let body = "";
		for await (const chunk of req) body += chunk;
		const { authority } = JSON.parse(body);
		res.writeHead(200, { "Content-Type": "application/json" });
		res.end(JSON.stringify(signs ? signedFor(authority) : {}));
	});
	await listen(signer);

	const requests = [];
	const site = http.createServer((req, res) => {
		requests.push({ host: req.headers.host, path: req.url, headers: req.headers });
		handler(req, res);
	});
	await listen(site);

	const proxy = http.createServer((req, res) => {
		// A plain-http request comes to the proxy in absolute form, from undici and Chromium alike.
		const target = new URL(req.url);
		const upstream = http.request(
			{ host: "127.0.0.1", port: site.address().port, path: target.pathname + target.search, method: req.method, headers: req.headers },
			(r) => {
				res.writeHead(r.statusCode, r.headers);
				r.pipe(res);
			},
		);
		// A dropped connection on either side drops the other, as smokescreen does.
		upstream.on("error", () => res.destroy());
		res.on("close", () => upstream.destroy());
		req.pipe(upstream);
	});
	proxy.on("connect", (req, socket, head) => {
		// What smokescreen answers for a host it cannot resolve or reach.
		if (req.url.startsWith("gone.test:")) return socket.end("HTTP/1.1 502 Bad Gateway\r\n\r\n");
		const upstream = net.connect(site.address().port, "127.0.0.1", () => {
			socket.write("HTTP/1.1 200 Connection Established\r\n\r\n");
			upstream.write(head);
			upstream.pipe(socket);
			socket.pipe(upstream);
		});
		upstream.on("error", () => socket.destroy());
		socket.on("error", () => upstream.destroy());
	});
	await listen(proxy);

	return {
		requests,
		/** Requests the site saw for `path` on any host. */
		requestsFor: (path) => requests.filter((r) => r.path === path),
		proxyUrl: `http://127.0.0.1:${proxy.address().port}`,
		async start(env = {}) {
			Object.assign(process.env, { PROXY_URL: this.proxyUrl, SIGNER_URL: `http://127.0.0.1:${signer.address().port}/sign` }, env);
			const service = await import("../app.js");
			await listen(service.server);
			const base = `http://127.0.0.1:${service.server.address().port}`;
			return {
				post: async (path, body) => {
					const r = await fetch(base + path, { method: "POST", body: JSON.stringify(body) });
					return { status: r.status, body: await r.json() };
				},
				/** A link fetched and, where the fetch answers, its page extracted, as the gateway asks for both. */
				extractLink: async (url) => {
					const fetched = await fetch(base + "/fetch", { method: "POST", body: JSON.stringify(FETCH(url)) });
					if (!fetched.ok) return { status: fetched.status, body: await fetched.json() };
					const headers = { "Yapit-Url": fetched.headers.get("yapit-url"), "Yapit-Status": fetched.headers.get("yapit-status") };
					if (fetched.headers.has("content-type")) headers["Content-Type"] = fetched.headers.get("content-type");
					const r = await fetch(base + "/extract-fetched", { method: "POST", headers, body: await fetched.arrayBuffer() });
					return { status: r.status, body: await r.json() };
				},
				/** The service's response itself, its body unread. */
				send: (path, body) => fetch(base + path, { method: "POST", body: JSON.stringify(body) }),
				close: async () => {
					await service.closeBrowser();
					service.server.close();
					site.closeAllConnections();
					site.close();
					proxy.closeAllConnections();
					proxy.close();
					signer.close();
				},
			};
		},
	};
}

export function html(res, body, status = 200, headers = {}) {
	res.writeHead(status, { "Content-Type": "text/html; charset=utf-8", ...headers });
	res.end(body);
}

export function text(res, body, status = 200) {
	res.writeHead(status, { "Content-Type": "text/plain" });
	res.end(body);
}

export function redirect(res, location) {
	res.writeHead(302, { Location: location });
	res.end();
}

export const ARTICLE = `<!doctype html><html><head><title>A walk in Vienna</title></head><body><article>
<h1>A walk in Vienna</h1>
<p>We walked from the Ringstrasse to the Prater and back again, stopping at every bakery on the way.</p>
<p>The coffee was strong, the cake was stronger, and the city was quiet in the early morning light.</p>
</article></body></html>`;

/** An app shell: no text until a script runs, so the cascade reaches Chromium. */
export const SHELL = `<!doctype html><html><head><title>App</title></head><body><div id="root"></div></body></html>`;

/** An app shell whose script writes the article, as an SPA does. */
export const RENDERED = SHELL.replace(
	"</body>",
	`<script>document.getElementById("root").innerHTML = ${JSON.stringify(ARTICLE.match(/<article>[\s\S]*<\/article>/)[0])};</script></body>`,
);

/** The service's fetch of a link, as the gateway asks for it. */
export const FETCH = (url) => ({ url, max_bytes: 100 * 1024 * 1024 });

export function signedFor(authority) {
	return {
		"Signature-Agent": '"https://yapit.example"',
		"Signature-Input": `sig1=("@authority" "signature-agent");stub="${authority}"`,
		Signature: `sig1=:${Buffer.from(authority).toString("base64")}:`,
	};
}

function listen(server) {
	return new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
}
