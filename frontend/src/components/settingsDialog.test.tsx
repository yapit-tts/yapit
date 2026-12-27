import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { AddressedSettings } from "./settingsDialog";
import { AccountSchemeProvider } from "@/hooks/useAccountScheme";
import { SettingsProvider } from "@/hooks/useSettings";
import WhatsNewPage from "@/pages/WhatsNewPage";

vi.mock("@/api", () => ({ useApi: () => ({ api: {}, isAnonymous: true }) }));

afterEach(cleanup);

function Address() {
  const { pathname, search } = useLocation();
  return <output>{pathname + search}</output>;
}

it("the link in the news opens the settings at the custom theme, and closing them returns to the news", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }));
  Element.prototype.scrollIntoView = vi.fn();
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  render(
    <MemoryRouter initialEntries={["/whats-new"]}>
      <SettingsProvider>
        <AccountSchemeProvider>
          <WhatsNewPage />
          <AddressedSettings />
          <Address />
        </AccountSchemeProvider>
      </SettingsProvider>
    </MemoryRouter>,
  );
  await act(async () => { fireEvent.click(screen.getByRole("link", { name: "Make a theme" })); });
  expect(screen.getByLabelText("The AI's answer")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Copy prompt" })).toHaveFocus();

  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Close" })); });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.querySelector("output")).toHaveTextContent(/^\/whats-new$/);
});
