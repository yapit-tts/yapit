interface PublicPage {
  title: string;
  description: string;
  /** What a link preview shows, where it differs from the title and description. */
  card?: { title: string; description: string };
}

/** The pages anyone can read, crawlers included; each is served as static HTML and listed in the sitemap. */
export const PUBLIC_PAGES = {
  "/": {
    title: "Yapit - Free Open-Source Text-to-Speech",
    description:
      "Free, open-source text-to-speech app. Listen to documents, web pages, and text with natural-sounding AI voices.",
    card: {
      title: "Yapit - Listen to anything",
      description: "Read documents, web pages, and text aloud with natural-sounding voices.",
    },
  },
  "/tips": {
    title: "Tips and FAQ - Yapit",
    description:
      "How to use Yapit: keyboard shortcuts, free local voices in the browser, document processing, markdown export, billing and common questions.",
  },
  "/about": {
    title: "About Yapit",
    description:
      "Why Yapit exists and what it does: open-source text-to-speech for papers, books and web pages, with math, citations and tables handled.",
  },
  "/whats-new": {
    title: "What's new - Yapit",
    description: "What you can do with Yapit that you could not do before, newest first.",
  },
  "/subscription": {
    title: "Plans - Yapit",
    description: "Yapit's plans: free local voices, unlimited Kokoro voices on our servers, and AI-transformed pages.",
  },
  "/terms": {
    title: "Terms of Service - Yapit",
    description: "The terms for using Yapit, the text-to-speech service at yapit.md.",
  },
  "/privacy": {
    title: "Privacy Policy - Yapit",
    description: "What Yapit collects, how documents and audio are stored, and who processes the data.",
  },
  "/bot": {
    title: "Yapit's fetcher - Yapit",
    description: "How the Yapit/1.0 user agent fetches pages, how it identifies itself, and how to block it.",
  },
} as const satisfies Record<string, PublicPage>;

export type PublicPath = keyof typeof PUBLIC_PAGES;

/** Second addresses of a public page; each names that page as its canonical. */
export const ALIASES: Record<string, PublicPath> = { "/pricing": "/subscription" };

/** Where yapit.md's prices are, for a reader the app cannot fetch them for; an instance without a site has none. */
export const PRICES_URL = import.meta.env.VITE_SITE_URL && `${import.meta.env.VITE_SITE_URL}/api/v1/billing/plans`;

export const DEFAULT_TITLE = PUBLIC_PAGES["/"].title;

export function titleOf(pathname: string): string {
  const pages: Record<string, PublicPage> = PUBLIC_PAGES;
  return pages[ALIASES[pathname] ?? pathname]?.title ?? DEFAULT_TITLE;
}
