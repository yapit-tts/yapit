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
import WhatsNewPage from "@/pages/WhatsNewPage";
import { ALIASES, PRICES_URL, PUBLIC_PAGES, type PublicPath } from "@/publicPages";

const PAGES: Record<PublicPath, ComponentType> = {
  "/": TextInputPage,
  "/tips": TipsPage,
  "/about": AboutPage,
  "/whats-new": WhatsNewPage,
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

/** The files nginx serves in place of the built index.html, robots.txt and llms.txt, by their path in the web root. */
export function renderSite(template: string, robots: string, llms: string): Record<string, string> {
  const site = import.meta.env.VITE_SITE_URL ?? "";
  const files: Record<string, string> = { "index.html": fill(template, { head: head(site), body: appBody() }) };
  const fileOf = (path: string) => `pages${path === "/" ? "/index" : path}.html`;
  for (const path of PATHS) files[fileOf(path)] = fill(template, { head: head(site, path), body: pageBody(path) });
  for (const [alias, path] of Object.entries(ALIASES)) files[fileOf(alias)] = files[fileOf(path)];
  files["llms.txt"] = fill(llms, { prices: PRICES_URL ? pricesLink(PRICES_URL) : "" });
  if (site) {
    files["sitemap.xml"] = sitemap(site);
    files["robots.txt"] = `${robots.trimEnd()}\n\nSitemap: ${site}/sitemap.xml\n`;
  }
  return files;
}

function fill(template: string, slots: Record<string, string>): string {
  return Object.entries(slots).reduce((html, [slot, content]) => {
    const marker = `<!--${slot}-->`;
    if (!html.includes(marker)) throw new Error(`no ${marker} to fill`);
    return html.replace(marker, () => content);
  }, template);
}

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

function appBody(): string {
  return withoutScripts(
    <div className="container max-w-3xl mx-auto py-12 px-6 space-y-4">
      <h1 className="text-4xl font-bold">Yapit</h1>
      <p>This page of Yapit is an app and needs JavaScript.</p>
      <p>
        The text of a shared document at <code>/listen/{"{id}"}</code> is at <code>/listen/{"{id}"}/md</code>, as
        markdown.
      </p>
    </div>,
  );
}

/** The text for a reader that runs no scripts; index.html hides it from one that does. */
function withoutScripts(children: ReactNode): string {
  return renderToStaticMarkup(<main className="without-scripts">{children}</main>);
}

function pricesLink(url: string): string {
  return `- [Plans and prices](${url}): what each plan costs now, in euro cents (\`price_cents_monthly\`, \`price_cents_yearly\`), as JSON; no sign-in needed`;
}

function sitemap(site: string): string {
  return `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${PATHS.map((path) => `  <url><loc>${site}${path}</loc></url>`).join("\n")}
</urlset>
`;
}
