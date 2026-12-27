import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { AddressedSettings } from "./settingsDialog";
import { WhatsNewBanner } from "./whatsNewBanner";
import { SidebarProvider } from "@/components/ui/sidebar";
import { AccountSchemeProvider } from "@/hooks/useAccountScheme";
import { SettingsProvider } from "@/hooks/useSettings";
import { noteVisit } from "@/lib/newsSeen";

vi.mock("@/api", () => ({ useApi: () => ({ api: {}, isAnonymous: true }) }));

afterEach(cleanup);

function Address() {
  const { pathname, search, state } = useLocation();
  return <output>{JSON.stringify([pathname + search, state])}</output>;
}

it("the banner's link opens the custom scheme over the document being read, and closing the settings returns to it", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }));
  Element.prototype.scrollIntoView = vi.fn();
  localStorage.setItem("yapit_anonymous_id", "a-reader");
  noteVisit();
  const page = { pathname: "/listen/a-book", state: { documentTitle: "A book" } };
  render(
    <MemoryRouter initialEntries={[page]}>
      <SettingsProvider>
        <AccountSchemeProvider>
          <SidebarProvider>
            <WhatsNewBanner bottom="0" />
          </SidebarProvider>
          <AddressedSettings />
          <Address />
        </AccountSchemeProvider>
      </SettingsProvider>
    </MemoryRouter>,
  );
  await act(async () => { fireEvent.click(screen.getByRole("link", { name: "Make a scheme" })); });
  expect(screen.getByLabelText("The AI's answer")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Copy prompt" })).toHaveFocus();

  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Close" })); });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(JSON.parse(document.querySelector("output")!.textContent!)).toEqual(["/listen/a-book", page.state]);
});
