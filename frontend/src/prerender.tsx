import type { ComponentType, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { StaticRouter } from "react-router";
import { AuthContext, type Auth } from "@/hooks/useAuthUser";
import AboutPage from "@/pages/AboutPage";
import BotPage from "@/pages/BotPage";
import PrivacyPage from "@/pages/PrivacyPage";
import SubscriptionPage from "@/pages/SubscriptionPage";
import TermsPage from "@/pages/TermsPage";
import TextInputPage from "@/pages/TextInputPage";
import TipsPage from "@/pages/TipsPage";
import { ALIASES, PUBLIC_PAGES, type PublicPath } from "@/publicPages";

const PAGES: Record<PublicPath, ComponentType> = {
  "/": TextInputPage,
  "/tips": TipsPage,
  "/about": AboutPage,
  "/subscription": SubscriptionPage,
  "/terms": TermsPage,
  "/privacy": PrivacyPage,
  "/bot": BotPage,
};

const PATHS = Object.keys(PAGES) as PublicPath[];

const GUEST: Auth = {
  user: null,
  authEnabled: true,
  providers: [],
  passkeys: false,
  signOut: async () => {},
  refresh: async () => {},
};

/** The app's text for a reader that runs no scripts; index.html hides it from one that does. */
const withoutScripts = (children: ReactNode) =>
  renderToStaticMarkup(<main className="without-scripts">{children}</main>);

function pageBody(path: PublicPath): string {
  const Page = PAGES[path];
  return withoutScripts(
    <AuthContext value={GUEST}>
      <StaticRouter location={path}>
        <Page />
      </StaticRouter>
    </AuthContext>,
  );
}

const appBody = () =>
  withoutScripts(
    <div className="container max-w-3xl mx-auto py-12 px-6 space-y-4">
      <h1 className="text-4xl font-bold">Yapit</h1>
      <p>This page of Yapit is an app and needs JavaScript.</p>
      <p>
        The text of a shared document at <code>/listen/{"{id}"}</code> is at <code>/listen/{"{id}"}/md</code>, as
        markdown.
      </p>
      <p>
        What Yapit is: <a href="/about" className="text-primary underline">About</a>,{" "}
        <a href="/tips" className="text-primary underline">Tips</a>.
      </p>
    </div>,
  );

/** The head of a public page, or without a path that of every other route, which names no address as its own. */
function head(site: string, path?: PublicPath): string {
  const page = PUBLIC_PAGES[path ?? "/"];
  const card = "card" in page ? page.card : page;
  const image = `${site}/og-image.png`;
  return renderToStaticMarkup(
    <>
      <title>{page.title}</title>
      <meta name="description" content={page.description} />
      {site && path && <link rel="canonical" href={site + path} />}
      {site && path && <meta property="og:url" content={site + path} />}
      <meta property="og:type" content="website" />
      <meta property="og:title" content={card.title} />
      <meta property="og:description" content={card.description} />
      <meta property="og:image" content={image} />
      <meta name="twitter:card" content="summary_large_image" />
      <meta name="twitter:title" content={card.title} />
      <meta name="twitter:description" content={card.description} />
      <meta name="twitter:image" content={image} />
    </>,
  );
}

const sitemap = (site: string) => `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${PATHS.map((path) => `  <url><loc>${site}${path}</loc></url>`).join("\n")}
</urlset>
`;

function fill(template: string, slots: Record<string, string>): string {
  return Object.entries(slots).reduce((html, [slot, content]) => {
    const marker = `<!--${slot}-->`;
    if (!html.includes(marker)) throw new Error(`index.html has no ${marker}`);
    return html.replace(marker, () => content);
  }, template);
}

/**
 * The files nginx serves in place of the built index.html and robots.txt, by their path in the web root.
 * `site` is the origin the pages are canonical at, empty for an instance that has none.
 */
export function renderSite(template: string, robots: string, site: string): Record<string, string> {
  const files: Record<string, string> = { "index.html": fill(template, { head: head(site), body: appBody() }) };
  const fileOf = (path: string) => `pages${path === "/" ? "/index" : path}.html`;
  for (const path of PATHS) files[fileOf(path)] = fill(template, { head: head(site, path), body: pageBody(path) });
  for (const [alias, path] of Object.entries(ALIASES)) files[fileOf(alias)] = files[fileOf(path)];
  if (site) {
    files["sitemap.xml"] = sitemap(site);
    files["robots.txt"] = `${robots.trimEnd()}\n\nSitemap: ${site}/sitemap.xml\n`;
  }
  return files;
}

export const SITE = import.meta.env.VITE_SITE_URL ?? "";
