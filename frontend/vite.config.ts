import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "path";
import tailwindcss from "@tailwindcss/vite";
import { build, type Plugin, type Rollup } from "vite";

const alias = { "@": path.resolve(__dirname, "./src") };

/** Inlines src/boot.ts ahead of the app, so the reader's scheme is on before the first paint. */
function inlineBoot(): Plugin {
	return {
		name: "inline-boot",
		transformIndexHtml: {
			// Ahead of the stylesheet's link: a script after it waits for the stylesheet, and the page may paint first.
			order: "pre",
			async handler() {
				const [{ output }] = (await build({
					configFile: false,
					logLevel: "warn",
					resolve: { alias },
					build: {
						write: false,
						lib: {
							entry: path.resolve(__dirname, "./src/boot.ts"),
							formats: ["iife"],
							name: "boot",
						},
					},
				})) as Rollup.RollupOutput[];
				return [{ tag: "script", children: output[0].code, injectTo: "head" }];
			},
		},
	};
}

// https://vite.dev/config/
export default defineConfig(() => {
	return {
		plugins: [
			react({
				babel: {
					plugins: [["babel-plugin-react-compiler"]],
				},
			}),
			tailwindcss(),
			inlineBoot(),
		],
		resolve: {
			alias,
		},
		server: {
			fs: {
				allow: [".", ".."],
			},
			proxy: {
				// Same origin as in prod, so the session cookie reaches the gateway
				"/api": {
					target: "http://localhost:8000",
					rewrite: (path) => path.replace(/^\/api/, ""),
					ws: true,
				},
				"/images": {
					target: "http://localhost:8000",
					changeOrigin: true,
				},
			},
		},
		test: {
			globals: true,
			environment: "jsdom",
			setupFiles: ["./src/test-setup.ts"],
		},
	};
});
