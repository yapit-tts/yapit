import { beforeEach, expect, it, vi } from "vitest";
import { endBanner, NEWS_SEEN_KEY, unendedBanner, unseenNews } from "./newsSeen";
import type { NewsEntry } from "@/whatsNew";

const [plain, shownOff, old] = vi.hoisted((): NewsEntry[] => [
  { date: "2026-03-01", title: "Plain", text: "" },
  { date: "2026-02-01", title: "Shown off", text: "", banner: { text: "", picture: { src: "", width: 1, height: 1 } } },
  { date: "2026-01-01", title: "Old", text: "" },
]);
vi.mock("@/whatsNew", () => ({ NEWS: [plain, shownOff, old] }));

beforeEach(() => localStorage.clear());

it.each([
  ["nothing", "", plain, shownOff],
  ["the oldest entry", old.date, plain, shownOff],
  ["all but an entry with no banner", shownOff.date, plain, null],
  ["everything", plain.date, null, null],
])("a reader who saw %s has the newest entry as news, and the newest one that has a banner in the banner", (_, seen, news, banner) => {
  localStorage.setItem(NEWS_SEEN_KEY, seen);
  expect([unseenNews(), unendedBanner()]).toEqual([news, banner]);
});

it("a banner that was ended leaves the news", () => {
  localStorage.setItem(NEWS_SEEN_KEY, "");
  endBanner();
  expect([unseenNews(), unendedBanner()]).toEqual([plain, null]);
});
