import { expect, it } from "vitest";
import { ENTRIES, newsFor, type NewsEntry } from "./whatsNew";

const dates = ENTRIES.map(({ date }) => date);

it("every entry is dated later than the one under it, or readers who saw that one would never hear of it", () => {
  for (const date of dates) expect(date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  expect(dates).toEqual([...new Set(dates)].sort().reverse());
});

it("news that is true of one kind of instance is left out on the other", () => {
  const entry = (title: string, only?: NewsEntry["only"]): NewsEntry => ({ date: "2026-01-01", title, text: "", only });
  const entries = [entry("plans", "yapit.md"), entry("voices"), entry("backups", "selfhost")];
  expect(newsFor("yapit.md", entries).map(({ title }) => title)).toEqual(["plans", "voices"]);
  expect(newsFor("selfhost", entries).map(({ title }) => title)).toEqual(["voices", "backups"]);
});
