import { NEWS, type NewsEntry } from "@/whatsNew";

export const NEWS_SEEN_KEY = "yapit-whats-new-seen";

/** Kept apart from what was seen: closing the banner leaves the sidebar's row. */
export const BANNER_ENDED_KEY = "yapit-whats-new-banner-ended";

const NEWEST = NEWS[0]?.date ?? "";
const NEWEST_WITH_BANNER = NEWS.find(({ banner }) => banner);

/**
 * Tells a first visit, which has missed nothing, from a reader who was here before there was news to see: their
 * browser holds something of Yapit's. So it runs before anything of this visit is stored.
 */
export function noteVisit(): void {
  try {
    if (localStorage.getItem(NEWS_SEEN_KEY) !== null) return;
    const returning = Object.keys(localStorage).some((key) => key.startsWith("yapit"));
    localStorage.setItem(NEWS_SEEN_KEY, returning ? "" : NEWEST);
  } catch {
    // A browser that keeps nothing is shown no news, as it would be shown again on every visit
  }
}

const listeners = new Set<() => void>();

function note(key: string, date: string): void {
  try {
    localStorage.setItem(key, date);
  } catch {
    return;
  }
  listeners.forEach((listener) => listener());
}

/** Ends the news in the sidebar's row and in the banner. */
export const markNewsSeen = () => note(NEWS_SEEN_KEY, NEWEST);

export const endBanner = () => note(BANNER_ENDED_KEY, NEWEST);

export function subscribeNewsSeen(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

/** The newest entry, unless this browser has seen it or keeps no record of what it has seen. */
export function unseenNews(): NewsEntry | null {
  try {
    const seen = localStorage.getItem(NEWS_SEEN_KEY);
    return seen !== null && NEWEST > seen ? NEWS[0] : null;
  } catch {
    return null;
  }
}

/** The newest entry with a banner, unless this browser has seen the entry or ended its banner. */
export function unendedBanner(): NewsEntry | null {
  if (!NEWEST_WITH_BANNER || !unseenNews()) return null;
  const { date } = NEWEST_WITH_BANNER;
  return date > localStorage.getItem(NEWS_SEEN_KEY)! && date > (localStorage.getItem(BANNER_ENDED_KEY) ?? "")
    ? NEWEST_WITH_BANNER
    : null;
}
