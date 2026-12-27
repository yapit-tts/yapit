import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { AddressedSettings } from "./settingsDialog";
import { AccountSchemeProvider } from "@/hooks/useAccountScheme";
import { SettingsProvider } from "@/hooks/useSettings";

vi.mock("@/api", () => ({ useApi: () => ({ api: {}, isAnonymous: true }) }));

afterEach(cleanup);

function Address() {
  const { pathname, search, hash, state } = useLocation();
  return <output>{JSON.stringify([pathname + search + hash, state])}</output>;
}

it("the address opens the settings with the custom scheme's box open, and closing them leaves the page as it was", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }));
  Element.prototype.scrollIntoView = vi.fn();
  const page = { pathname: "/listen/a-book", hash: "#chapter-2", state: { documentTitle: "A book" } };
  render(
    <MemoryRouter initialEntries={[{ ...page, search: "?page=2&settings=custom-scheme" }]}>
      <SettingsProvider>
        <AccountSchemeProvider>
          <AddressedSettings />
          <Address />
        </AccountSchemeProvider>
      </SettingsProvider>
    </MemoryRouter>,
  );
  expect(screen.getByLabelText("The AI's answer")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Copy prompt" })).toHaveFocus();

  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Close" })); });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(JSON.parse(document.querySelector("output")!.textContent!)).toEqual(["/listen/a-book?page=2#chapter-2", page.state]);
});
