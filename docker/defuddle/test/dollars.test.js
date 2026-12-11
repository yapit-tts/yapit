// A dollar in a page's text is text, written `\$` in the markdown; a formula is math, written `$…$`.
import { after, test } from "node:test";
import assert from "node:assert/strict";
import { html, stubWeb, text } from "./stub-web.js";

const PRICES = `<p>The basic plan costs $10 a month and the family plan costs $20 a month, billed once a year.</p>
<p>Either can be cancelled at any time, and the first month of each is free for every new reader.</p>
<p>Your plan's name is in <code>$PLAN</code> on every machine you set up.</p>`;

// KaTeX's rendered output, as a server that renders with KaTeX writes it.
const KATEX = `<p>Its energy is <span class="katex"><span class="katex-mathml"><math><semantics><mrow><mi>m</mi><msup><mi>c</mi><mn>2</mn></msup></mrow>
<annotation encoding="application/x-tex">mc^2</annotation></semantics></math></span><span class="katex-html" aria-hidden="true">mc²</span></span> at rest.</p>`;

const MATHML = `<p>The sum is <math><mrow><mi>a</mi><mo>+</mo><mi>b</mi></mrow></math> in both cases.</p>`;

// MathJax v3's rendered output, its assistive MathML beside what it draws.
const MATHJAX = `<p>The ratio is <mjx-container class="MathJax" jax="CHTML"><mjx-math aria-hidden="true"><mjx-mi>x</mjx-mi></mjx-math>
<mjx-assistive-mml><math><mfrac><mi>x</mi><mi>y</mi></mfrac></math></mjx-assistive-mml></mjx-container> here.</p>`;

// TeX written into the page's text, for a renderer in the browser to draw; `$n$` holds no TeX command.
const RAW_TEX = `<p>The area is $\\pi r^2$ for a circle, and each of the $n$ circles is drawn once.</p>`;

// What a page that loads a renderer has in its head: by default neither MathJax nor KaTeX reads a single dollar.
const MATHJAX_DEFAULT = `<script src="/mathjax/tex-chtml.js"></script>`;
const MATHJAX_DOLLARS = `<script>MathJax = { tex: { inlineMath: [["$", "$"], ["\\\\(", "\\\\)"]] } };</script>${MATHJAX_DEFAULT}`;
const KATEX_DOLLARS = `<script src="/katex/contrib/auto-render.js"></script>
<script>renderMathInElement(document.body, { delimiters: [{ left: "$$", right: "$$", display: true }, { left: "$", right: "$", display: false }] });</script>`;

const page = (body, head = "") =>
	`<!doctype html><html><head><title>Plans</title>${head}</head><body><article><h1>Plans</h1>${body}</article></body></html>`;

const shell = (body, head = "") =>
	`<!doctype html><html><head><title>Plans</title>${head}</head><body><div id="root"></div>
<script>document.getElementById("root").innerHTML = ${JSON.stringify(`<article><h1>Plans</h1>${body}</article>`)};</script></body></html>`;

const PAGES = {
	"/prices": page(PRICES),
	"/prices-rendered": shell(PRICES),
	"/prices-with-mathjax": page(PRICES, MATHJAX_DEFAULT),
	"/math": page(PRICES + KATEX + MATHML + MATHJAX),
	"/math-rendered": shell(PRICES + KATEX + MATHML + MATHJAX),
	"/tex-mathjax": page(RAW_TEX, MATHJAX_DOLLARS),
	"/tex-katex": page(RAW_TEX, KATEX_DOLLARS),
	"/tex-mathjax-rendered": shell(RAW_TEX, MATHJAX_DOLLARS),
	"/tex-drawn": shell(PRICES + MATHJAX, MATHJAX_DOLLARS),
	"/tex-without-renderer": page(RAW_TEX),
};

const web = await stubWeb((req, res) => {
	if (req.url === "/robots.txt") return text(res, "User-agent: *\nAllow: /\n");
	if (req.url.endsWith(".js")) return text(res, "");
	html(res, PAGES[req.url]);
});
const service = await web.start();
after(() => service.close());

const extract = async (path) => (await service.extractLink(`http://site.test${path}`)).body;

const PRICES_AS_TEXT = /costs \\\$10 a month and the family plan costs \\\$20 a month/;

for (const [path, method] of [
	["/prices", "static"],
	["/prices-rendered", "playwright"],
	["/prices-with-mathjax", "static"],
]) {
	test(`dollar amounts in a page's text stay text, and code as written (${path}, ${method})`, async () => {
		const body = await extract(path);
		assert.equal(body.extraction_method, method);
		assert.match(body.markdown, PRICES_AS_TEXT);
		assert.match(body.markdown, /in `\$PLAN` on every/);
	});
}

test("dollar amounts in uploaded HTML stay text", async () => {
	const { body } = await service.post("/extract", { html: page(PRICES), url: "http://site.test/prices" });
	assert.equal(body.extraction_method, "html-direct");
	assert.match(body.markdown, PRICES_AS_TEXT);
});

for (const [path, method] of [
	["/math", "static"],
	["/math-rendered", "playwright"],
]) {
	test(`KaTeX, MathML and MathJax formulas stay math (${method})`, async () => {
		const body = await extract(path);
		assert.equal(body.extraction_method, method);
		assert.match(body.markdown, /energy is \$mc\^2\$ at rest/);
		assert.match(body.markdown, /sum is \$a ?\+ ?b\$ in both/);
		assert.match(body.markdown, /ratio is \$\\frac\{x\}\{y\}\$ here/);
	});
}

for (const [path, method] of [
	["/tex-mathjax", "static"],
	["/tex-katex", "static"],
	["/tex-mathjax-rendered", "playwright"],
]) {
	test(`TeX in the text of a page whose renderer reads single dollars is math (${path}, ${method})`, async () => {
		const body = await extract(path);
		assert.equal(body.extraction_method, method);
		assert.match(body.markdown, /area is \$\\pi r\^2\$ for a circle, and each of the \$n\$ circles/);
	});
}

test("once the renderer has drawn the page's TeX, the dollars left in its text are text", async () => {
	const body = await extract("/tex-drawn");
	assert.equal(body.extraction_method, "playwright");
	assert.match(body.markdown, PRICES_AS_TEXT);
	assert.match(body.markdown, /ratio is \$\\frac\{x\}\{y\}\$ here/);
});

test("TeX in the text of a page that loads no renderer is text, as the browser shows it", async () => {
	const { markdown } = await extract("/tex-without-renderer");
	assert.ok(markdown.includes(String.raw`area is \$\\pi r^2\$ for a circle`), markdown);
});
