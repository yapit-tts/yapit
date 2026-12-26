// Writes the static HTML of the public pages into dist/, from the bundle `vite build --ssr` makes of src/prerender.tsx.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";

// Components read these while rendering: a browser that has never stored anything
globalThis.localStorage = { getItem: () => null };
globalThis.navigator ??= { userAgent: "" };

const { renderSite } = await import("./dist-ssr/prerender.js");

const dist = path.join(import.meta.dirname, "dist");
const read = (file) => readFile(path.join(dist, file), "utf8");
const files = renderSite(await read("index.html"), await read("robots.txt"), await read("llms.txt"));
for (const [file, content] of Object.entries(files)) {
	const target = path.join(dist, file);
	await mkdir(path.dirname(target), { recursive: true });
	await writeFile(target, content);
}
console.log(`prerendered ${Object.keys(files).join(", ")}`);
