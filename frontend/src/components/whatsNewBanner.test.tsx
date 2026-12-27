import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SidebarProvider } from "@/components/ui/sidebar";
import { NEWS_SEEN_KEY, noteVisit } from "@/lib/newsSeen";
import { NEWS } from "@/whatsNew";
import { WhatsNewBanner } from "./whatsNewBanner";

const banner = () => screen.queryByRole("complementary", { name: "What's new" });

function visit() {
  cleanup();
  noteVisit();
  render(
    <MemoryRouter>
      <SidebarProvider>
        <WhatsNewBanner bottom="0" />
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

it("a reader who was here before there was news sees the newest entry, on every visit until they end it", () => {
  beenHereBefore();
  visit();
  visit();
  expect(banner()).toHaveTextContent(NEWS[0].title);
});

it.each([
  ["closing", () => screen.getByRole("button", { name: "Dismiss" })],
  ["following", () => screen.getByRole("link")],
])("%s it ends it for good", (_, control) => {
  beenHereBefore();
  visit();
  fireEvent.click(control());
  expect(banner()).toBeNull();
  visit();
  expect(banner()).toBeNull();
});

it("closing it in one tab ends it in the others", () => {
  beenHereBefore();
  visit();
  act(() => {
    localStorage.setItem(NEWS_SEEN_KEY, NEWS[0].date);
    window.dispatchEvent(new StorageEvent("storage", { key: NEWS_SEEN_KEY }));
  });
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
  expect(banner()).toHaveTextContent(NEWS[0].title);
});

it.each(["getItem", "setItem"] as const)("a browser whose %s is refused shows none", (method) => {
  beenHereBefore();
  vi.spyOn(Storage.prototype, method).mockImplementation(() => {
    throw new DOMException("refused", "SecurityError");
  });
  visit();
  expect(banner()).toBeNull();
});
