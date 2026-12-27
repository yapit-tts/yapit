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
  const { pathname, search } = useLocation();
  return <output>{pathname + search}</output>;
}

it("the banner opens the settings at the custom scheme, and closing them leaves the start page", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }));
  Element.prototype.scrollIntoView = vi.fn();
  localStorage.setItem("yapit_anonymous_id", "a-reader");
  noteVisit();
  render(
    <MemoryRouter>
      <SettingsProvider>
        <AccountSchemeProvider>
          <SidebarProvider>
            <WhatsNewBanner />
          </SidebarProvider>
          <AddressedSettings />
          <Address />
        </AccountSchemeProvider>
      </SettingsProvider>
    </MemoryRouter>,
  );
  await act(async () => { fireEvent.click(screen.getByRole("link")); });
  expect(screen.getByLabelText("The AI's answer")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Copy prompt" })).toHaveFocus();

  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Close" })); });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.querySelector("output")).toHaveTextContent(/^\/$/);
});
