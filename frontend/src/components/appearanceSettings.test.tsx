import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AppearanceSettings } from "./appearanceSettings";
import { AccountSchemeProvider } from "@/hooks/useAccountScheme";
import { SettingsProvider } from "@/hooks/useSettings";
import { writeScheme } from "@/lib/scheme";
import { EXAMPLE_SCHEME } from "@/lib/schemePrompt";
import { SETTINGS_KEY } from "@/lib/settings";

vi.mock("@/api", () => ({ useApi: () => ({ api: {}, isAnonymous: true }) }));

const ANSWER = writeScheme({ ...EXAMPLE_SCHEME, colours: { ...EXAMPLE_SCHEME.colours, background: "#0b1d2a" } });

const page = () => document.documentElement.style.getPropertyValue("--background");
const kept = () => JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}").customScheme?.colours.background;
const press = (name: string) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
const paste = (value: string) =>
  act(async () => { fireEvent.change(screen.getByLabelText("The AI's answer"), { target: { value } }); });

function Settings({ open }: { open: boolean }) {
  return (
    <SettingsProvider>
      <AccountSchemeProvider>{open && <AppearanceSettings label="Theme" />}</AccountSchemeProvider>
    </SettingsProvider>
  );
}

let rerender: (ui: React.ReactNode) => void;
beforeEach(async () => {
  localStorage.clear();
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }));
  ({ rerender } = render(<Settings open />));
  await press("Add");
});
afterEach(cleanup);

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
