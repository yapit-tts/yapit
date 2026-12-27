import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AppearanceSettings } from "./appearanceSettings";
import { AccountSchemeProvider } from "@/hooks/useAccountScheme";
import { SettingsProvider } from "@/hooks/useSettings";
import { writeScheme } from "@/lib/scheme";
import { EXAMPLE_SCHEME } from "@/lib/schemePrompt";
import { SETTINGS_KEY } from "@/lib/settings";

const account = vi.hoisted(() => ({ isAnonymous: true, api: { get: vi.fn() } }));
vi.mock("@/api", () => ({ useApi: () => ({ ...account }) }));

const ANSWER = writeScheme({ ...EXAMPLE_SCHEME, colours: { ...EXAMPLE_SCHEME.colours, background: "#0b1d2a" } });

const page = () => document.documentElement.style.getPropertyValue("--background");
const kept = () => JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}").customScheme?.colours.background;
const press = (name: string) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
const paste = (value: string) =>
  act(async () => { fireEvent.change(screen.getByLabelText("The AI's answer"), { target: { value } }); });

function Settings({ open }: { open: boolean }) {
  return (
    <MemoryRouter>
      <SettingsProvider>
        <AccountSchemeProvider>{open && <AppearanceSettings label="Theme" />}</AccountSchemeProvider>
      </SettingsProvider>
    </MemoryRouter>
  );
}

let rerender: (ui: React.ReactNode) => void;
beforeEach(async () => {
  localStorage.clear();
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }));
  ({ rerender } = render(<Settings open />));
  await press("Add");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  account.isAnonymous = true;
});

it("a pasted scheme shows at once and is stored by Keep", async () => {
  await paste(ANSWER);
  expect([page(), kept()]).toEqual(["#0b1d2a", undefined]);
  await press("Keep");
  expect([page(), kept()]).toEqual(["#0b1d2a", "#0b1d2a"]);
});

it("no theme reads as chosen while a pasted scheme shows", async () => {
  const chosen = () => screen.queryAllByRole("button", { pressed: true }).map((button) => button.textContent);
  expect(chosen()).toContain("Charcoal");
  await paste(ANSWER);
  expect(chosen()).not.toContain("Charcoal");
  await press("Keep");
  expect(chosen()).toContain("Custom");
});

it.each([
  ["Cancel", () => press("Cancel")],
  ["closing the settings", () => act(async () => rerender(<Settings open={false} />))],
  ["a refused paste", () => paste(ANSWER.replace("#0b1d2a", "url(https://evil.example/x)"))],
])("%s takes a shown scheme off again", async (_, leave) => {
  await paste(ANSWER);
  await leave();
  expect([page(), kept()]).toEqual(["", undefined]);
  expect(screen.queryByRole("button", { name: "Keep" })).toBeNull();
});

it("the account is asked for a scheme while the box is open, and on after its prompt was copied", async () => {
  vi.useFakeTimers();
  account.isAnonymous = false;
  account.api.get.mockResolvedValue({ data: null });
  const asked = async () => {
    account.api.get.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    return account.api.get.mock.calls.length > 0;
  };
  cleanup();
  ({ rerender } = render(<Settings open />));
  await press("Add");
  expect(await asked()).toBe(true);
  await press("Cancel");
  expect(await asked()).toBe(false);
  await press("Add");
  await press("Copy prompt");
  await act(async () => rerender(<Settings open={false} />));
  expect(await asked()).toBe(true);
});
