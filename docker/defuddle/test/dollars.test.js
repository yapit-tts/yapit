// A dollar in a page's text is text, written `\$` in the markdown; a formula is math, written `$…$`.
import { after, test } from "node:test";
import assert from "node:assert/strict";
import { html, stubWeb, text } from "./stub-web.js";

const PRICES = `<p>The basic plan costs $10 a month and the family plan costs $20 a month, billed once a year.</p>
<p>Either can be cancelled at any time, and the first month of each is free for every new reader.</p>`;

// KaTeX's rendered output, as a server that renders with KaTeX writes it.
const KATEX = `<p>Its energy is <span class="katex"><span class="katex-mathml"><math><semantics><mrow><mi>m</mi><msup><mi>c</mi><mn>2</mn></msup></mrow>
<annotation encoding="application/x-tex">mc^2</annotation></semantics></math></span><span class="katex-html" aria-hidden="true">mc²</span></span> at rest.</p>`;

const MATHML = `<p>The sum is <math><mrow><mi>a</mi><mo>+</mo><mi>b</mi></mrow></math> in both cases.</p>`;

// MathJax v3's rendered output, its assistive MathML beside what it draws.
const MATHJAX = `<p>The ratio is <mjx-container class="MathJax" jax="CHTML"><mjx-math aria-hidden="true"><mjx-mi>x</mjx-mi></mjx-math>
<mjx-assistive-mml><math><mfrac><mi>x</mi><mi>y</mi></mfrac></math></mjx-assistive-mml></mjx-container> here.</p>`;

// TeX written into the page's text, for a renderer in the browser to draw; `$n$` holds no TeX command.
const RAW_TEX = `<p>The area is $\\pi r^2$ for a circle, and each of the $n$ circles is drawn once.</p>`;

const page = (body, head = "") =>
	`<!doctype html><html><head><title>Plans</title>${head}</head><body><article><h1>Plans</h1>${body}</article></body></html>`;

const shell = (body, head = "") =>
	`<!doctype html><html><head><title>Plans</title>${head}</head><body><div id="root"></div>
<script>document.getElementById("root").innerHTML = ${JSON.stringify(`<article><h1>Plans</h1>${body}</article>`)};</script></body></html>`;

const MATHJAX_SCRIPT = `<script src="/mathjax/tex-chtml.js"></script>`;

const PAGES = {
	"/prices": page(PRICES),
	"/prices-rendered": shell(PRICES),
	"/math": page(PRICES + KATEX + MATHML + MATHJAX),
	"/math-rendered": shell(PRICES + KATEX + MATHML + MATHJAX),
	"/tex-with-renderer": page(RAW_TEX, MATHJAX_SCRIPT),
	"/tex-with-renderer-rendered": shell(RAW_TEX, MATHJAX_SCRIPT),
	"/tex-without-renderer": page(RAW_TEX),
};

const web = await stubWeb((req, res) => {
	if (req.url === "/robots.txt") return text(res, "User-agent: *\nAllow: /\n");
	if (req.url === "/mathjax/tex-chtml.js") return text(res, "");
	html(res, PAGES[req.url]);
});
const service = await web.start();
after(() => service.close());

const extract = async (path) => (await service.extractLink(`http://site.test${path}`)).body;

for (const [path, method] of [
	["/prices", "static"],
	["/prices-rendered", "playwright"],
]) {
	test(`dollar amounts in a page's text stay text (${method})`, async () => {
		const body = await extract(path);
		assert.equal(body.extraction_method, method);
		assert.match(body.markdown, /costs \\\$10 a month and the family plan costs \\\$20 a month/);
	});
}

for (const [path, method] of [
	["/math", "static"],
	["/math-rendered", "playwright"],
]) {
	test(`KaTeX, MathML and MathJax formulas stay math beside dollar amounts (${method})`, async () => {
		const body = await extract(path);
		assert.equal(body.extraction_method, method);
		assert.match(body.markdown, /costs \\\$10 a month/);
		assert.match(body.markdown, /energy is \$mc\^2\$ at rest/);
		assert.match(body.markdown, /sum is \$a ?\+ ?b\$ in both/);
		assert.match(body.markdown, /ratio is \$\\frac\{x\}\{y\}\$ here/);
	});
}

for (const [path, method] of [
	["/tex-with-renderer", "static"],
	["/tex-with-renderer-rendered", "playwright"],
]) {
	test(`TeX in the text of a page that loads MathJax is math (${method})`, async () => {
		const body = await extract(path);
		assert.equal(body.extraction_method, method);
		assert.match(body.markdown, /area is \$\\pi r\^2\$ for a circle, and each of the \$n\$ circles/);
	});
}

test("TeX in the text of a page that loads no renderer is text, as the browser shows it", async () => {
	const { markdown } = await extract("/tex-without-renderer");
	assert.ok(markdown.includes(String.raw`area is \$\\pi r^2\$ for a circle`), markdown);
});
