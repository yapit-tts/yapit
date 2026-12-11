/**
 * Markdown from the content defuddle extracts, its math as `$…$`. A dollar in the page's text is escaped (`\$`),
 * so that "$10 … $20" opens no formula in the reader, unless the page writes TeX between dollars in its text for
 * MathJax or KaTeX to draw in the browser, and nothing has drawn it yet: the reader's dollarmath then draws it as
 * the page's renderer would.
 *
 * Turndown escapes the page's text and nothing else: code is never passed to `escape`, and defuddle's math rules
 * write their TeX past it. Overriding `TurndownService.prototype.escape` is turndown's documented way to change
 * what it escapes. defuddle's browser bundle carries a turndown of its own that this cannot reach, so content
 * extracted in Chromium is converted here.
 */

import { createRequire } from "node:module";

// defuddle/node exports no converter or parser of its own; the modules beside it are the ones it uses.
const fromDefuddle = createRequire(import.meta.resolve("defuddle/node"));
const TurndownService = fromDefuddle("turndown");
const { createMarkdownContent } = fromDefuddle("./markdown.js");

/** The page's HTML as a document, parsed as defuddle parses an HTML string. */
export const parseHTML = fromDefuddle("./utils/linkedom-compat.js").parseLinkedomHTML;

let escapeDollars;
const escapeMarkdown = TurndownService.prototype.escape;
TurndownService.prototype.escape = function (text) {
	const escaped = escapeMarkdown.call(this, text);
	return escapeDollars ? escaped.replaceAll("$", "\\$") : escaped;
};

/**
 * Whether the page's text holds `$…$` TeX still to be drawn: the page configures MathJax (`inlineMath`) or KaTeX's
 * auto-render (`delimiters`) to read a single dollar, which neither does by default, and holds no math either has
 * drawn. Self-contained, so Chromium can run it on the page as it stands.
 */
export function dollarsAreTex(doc = document) {
	const readsDollars = /inlineMath['"]?\s*:\s*\[[^;]{0,200}?\[\s*['"]\$['"]|left['"]?\s*:\s*['"]\$['"]/;
	return (
		Array.from(doc.querySelectorAll("script:not([src])")).some((s) => readsDollars.test(s.textContent)) &&
		!doc.querySelector("mjx-container, .MathJax, .katex")
	);
}

/** `content` is the HTML defuddle extracted from the page at `url`; `texInText` is `dollarsAreTex` of that page. */
export function toMarkdown(content, url, { texInText }) {
	// Turndown converts synchronously, so no other conversion reads the flag in between.
	escapeDollars = !texInText;
	return createMarkdownContent(content, url);
}
