/**
 * Markdown from the content defuddle extracts, its math as `$…$`. A dollar in the page's text is escaped (`\$`),
 * so that "$10 … $20" opens no formula in the reader, unless the page loads a TeX renderer: such a page writes its
 * TeX between dollars in its text for the renderer to draw, and the reader's dollarmath draws it the same way.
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

/** Whether the page loads MathJax or KaTeX. Self-contained, so Chromium can run it on the page as it stands. */
export function loadsTexRenderer(doc = document) {
	return Array.from(doc.querySelectorAll("script")).some((s) =>
		s.hasAttribute("src") ? /mathjax|katex/i.test(s.getAttribute("src")) : /MathJax\s*[.=]|renderMathInElement|katex\.render/.test(s.textContent),
	);
}

/** `content` is the HTML defuddle extracted from the page at `url`. */
export function toMarkdown(content, url, { texRenderer }) {
	// Turndown converts synchronously, so no other conversion reads the flag in between.
	escapeDollars = !texRenderer;
	return createMarkdownContent(content, url);
}
