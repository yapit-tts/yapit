import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SidebarProvider } from "@/components/ui/sidebar";
import { BANNER_ENDED_KEY, NEWS_SEEN_KEY, noteVisit, unseenNews } from "@/lib/newsSeen";
import type { NewsEntry } from "@/whatsNew";
import { WhatsNewBanner } from "./whatsNewBanner";

const [NEWEST, OLDER] = vi.hoisted((): NewsEntry[] => [
  { date: "2026-02-01", title: "Newest", text: "", link: { label: "Try it", to: "/tips" }, banner: { text: "Try the newest", picture: { src: "", width: 1, height: 1 } } },
  { date: "2026-01-01", title: "Older", text: "", banner: { text: "Try the older", picture: { src: "", width: 1, height: 1 } } },
]);
vi.mock("@/whatsNew", () => ({ NEWS: [NEWEST, OLDER] }));

const banner = () => screen.queryByRole("complementary", { name: "What's new" });

function visit(page = "/") {
  cleanup();
  noteVisit();
  render(
    <MemoryRouter initialEntries={[page]}>
      <SidebarProvider>
        <WhatsNewBanner />
      </SidebarProvider>
    </MemoryRouter>,
  );
}

const beenHereBefore = () => localStorage.setItem("yapit_anonymous_id", "a-reader");

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }));
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("a reader who was here before there was news sees the banner, on every visit until they end it", () => {
  beenHereBefore();
  visit();
  visit();
  expect(banner()).toHaveTextContent(NEWEST.banner!.text);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/tips");
});

it.each([
  ["closing", () => screen.getByRole("button", { name: "Dismiss" })],
  ["following", () => screen.getByRole("link")],
])("%s it ends it for good, and the news stays unseen", (_, control) => {
  beenHereBefore();
  visit();
  fireEvent.click(control());
  expect(banner()).toBeNull();
  visit();
  expect(banner()).toBeNull();
  expect(unseenNews()).toBe(NEWEST);
});

it.each([
  ["closing it", BANNER_ENDED_KEY],
  ["seeing the news", NEWS_SEEN_KEY],
])("%s in one tab ends it in the others", (_, key) => {
  beenHereBefore();
  visit();
  act(() => {
    localStorage.setItem(key, NEWEST.date);
    window.dispatchEvent(new StorageEvent("storage", { key }));
  });
  expect(banner()).toBeNull();
});

it.each(["/listen/a-book", "/tips"])("on %s it stays away", (page) => {
  beenHereBefore();
  visit(page);
  expect(banner()).toBeNull();
});

it("a first visit shows none, nor does the next one", () => {
  visit();
  expect(banner()).toBeNull();
  beenHereBefore();
  visit();
  expect(banner()).toBeNull();
});

it("a reader who saw an older entry sees one banner, for the newest", () => {
  localStorage.setItem(NEWS_SEEN_KEY, "2020-01-01");
  visit();
  expect(screen.getAllByRole("complementary")).toHaveLength(1);
  expect(banner()).toHaveTextContent(NEWEST.banner!.text);
});

it.each(["getItem", "setItem"] as const)("a browser whose %s is refused shows none", (method) => {
  beenHereBefore();
  vi.spyOn(Storage.prototype, method).mockImplementation(() => {
    throw new DOMException("refused", "SecurityError");
  });
  visit();
  expect(banner()).toBeNull();
});
