import { useRef } from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SidebarProvider } from "@/components/ui/sidebar";
import { NEWS_SEEN_KEY } from "@/lib/newsSeen";
import { NEWS } from "@/whatsNew";
import { WhatsNewRow } from "./whatsNewRow";

const onOpened = vi.fn();
const row = () => screen.queryByRole("link", { name: /What's new/ });
const flying = () => document.querySelector("body > li");

let land: () => void;
let reducedMotion: boolean;

function Footer() {
  const menuButton = useRef<HTMLButtonElement>(null);
  return (
    <ul>
      <WhatsNewRow menuButton={menuButton} onOpened={onOpened} />
      <li><button ref={menuButton}>Guest</button></li>
    </ul>
  );
}

function show(seen: string) {
  localStorage.setItem(NEWS_SEEN_KEY, seen);
  render(<MemoryRouter><SidebarProvider><Footer /></SidebarProvider></MemoryRouter>);
}

beforeEach(() => {
  localStorage.clear();
  onOpened.mockReset();
  reducedMotion = false;
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("reduced-motion") && reducedMotion,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  // jsdom animates nothing
  Element.prototype.animate = vi.fn(() => ({ finished: new Promise<void>((resolve) => { land = resolve; }) }) as unknown as Animation);
});
afterEach(cleanup);

it("a reader with news has a row naming it, and one who has seen it has none", () => {
  show("");
  expect(row()).toHaveTextContent(NEWS[0].title);
  cleanup();
  show(NEWS[0].date);
  expect(row()).toBeNull();
});

it("opening it sends the row to the menu, and is reported once it is there", async () => {
  show("");
  fireEvent.click(row()!);
  expect(row()).toBeNull();
  expect(flying()).toHaveTextContent("What's new");
  expect(onOpened).not.toHaveBeenCalled();
  await act(async () => land());
  expect(flying()).toBeNull();
  expect(onOpened).toHaveBeenCalledOnce();
});

it("putting it away sends the row to the menu and leaves the page as it is", async () => {
  show("");
  fireEvent.click(screen.getByRole("button", { name: "Put What's new away" }));
  expect(row()).toBeNull();
  expect(flying()).not.toBeNull();
  expect(screen.getByRole("button", { name: "Guest" })).toHaveFocus();
  await act(async () => land());
  expect(onOpened).not.toHaveBeenCalled();
});

it("news seen in another tab sends the row to the menu here", async () => {
  show("");
  act(() => {
    localStorage.setItem(NEWS_SEEN_KEY, NEWS[0].date);
    window.dispatchEvent(new StorageEvent("storage", { key: NEWS_SEEN_KEY }));
  });
  expect(row()).toBeNull();
  expect(flying()).not.toBeNull();
  await act(async () => land());
});

it("with reduced motion the row is gone without a flight", async () => {
  reducedMotion = true;
  show("");
  await act(async () => { fireEvent.click(row()!); });
  expect([row(), flying()]).toEqual([null, null]);
  expect(onOpened).toHaveBeenCalledOnce();
});
