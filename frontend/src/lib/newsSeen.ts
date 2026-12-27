import { NEWS, type NewsEntry } from "@/whatsNew";

export const NEWS_SEEN_KEY = "yapit-whats-new-seen";

const NEWEST = NEWS[0]?.date ?? "";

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

export function markNewsSeen(): void {
  try {
    localStorage.setItem(NEWS_SEEN_KEY, NEWEST);
  } catch {
    return;
  }
  listeners.forEach((listener) => listener());
}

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
