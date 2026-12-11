/**
 * Markdown from the content defuddle extracts, its math as `$…$` and every dollar of the page's text escaped
 * (`\$`), so that "$10 … $20" in a page's text opens no formula in the reader.
 *
 * Turndown escapes the page's text and nothing else: code is never passed to `escape`, and defuddle's math rules
 * write their TeX past it. Overriding `TurndownService.prototype.escape` is turndown's documented way to change
 * what it escapes. defuddle's browser bundle carries a turndown of its own that this cannot reach, so content
 * extracted in Chromium is converted here.
 */

import { createRequire } from "node:module";

// defuddle/node exports no converter of its own; the module beside it is the one it converts with.
const fromDefuddle = createRequire(import.meta.resolve("defuddle/node"));
const TurndownService = fromDefuddle("turndown");

const escapeMarkdown = TurndownService.prototype.escape;
TurndownService.prototype.escape = function (text) {
	return escapeMarkdown.call(this, text).replaceAll("$", "\\$");
};

/** `content` is the HTML defuddle extracted from the page at `url`. */
export const createMarkdownContent = fromDefuddle("./markdown.js").createMarkdownContent;
