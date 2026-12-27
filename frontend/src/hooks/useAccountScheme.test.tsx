import { act, cleanup, renderHook } from "@testing-library/react";
import type { PropsWithChildren } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AccountSchemeProvider, useAccountScheme } from "./useAccountScheme";
import { SettingsProvider, useSettings } from "./useSettings";
import { checkScheme, readScheme, writeScheme } from "@/lib/scheme";
import { EXAMPLE_SCHEME } from "@/lib/schemePrompt";
import { SETTINGS_KEY } from "@/lib/settings";

const server = vi.hoisted(() => ({
  isAnonymous: false,
  held: null as object | null,
  api: { get: vi.fn(), put: vi.fn() },
}));
vi.mock("@/api", () => ({ useApi: () => ({ api: server.api, isAnonymous: server.isAnonymous }) }));

const scheme = (background: string) =>
  checkScheme({ mode: "dark", colours: { ...EXAMPLE_SCHEME.colours, background } })!;
const [own, sent] = [scheme("#0b1d2a"), scheme("#2a0b1d")];

let sends = 0;
const take = (text: string) => (server.held = { ...readScheme(text).scheme, set_at: `send ${++sends}` });

const at = (url: string) => {
  if (url !== "/v1/users/me/theme") throw new Error(`404 ${url}`);
};

const wrapper = ({ children }: PropsWithChildren) => (
  <SettingsProvider><AccountSchemeProvider>{children}</AccountSchemeProvider></SettingsProvider>
);
const open = () => renderHook(() => ({ ...useAccountScheme(), ...useSettings() }), { wrapper });
const page = () => document.documentElement.style.getPropertyValue("--background");

beforeEach(() => {
  localStorage.clear();
  server.isAnonymous = false;
  server.held = null;
  server.api.get.mockReset().mockImplementation(async (url) => { at(url); return { data: server.held }; });
  server.api.put.mockReset().mockImplementation(async (url, { text }) => { at(url); return { data: take(text) }; });
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const aFewSeconds = () => act(async () => { await vi.advanceTimersByTimeAsync(5000); });

it("a page wears the account's scheme at load, and one sent later at focus", async () => {
  take(writeScheme(own));
  await act(async () => { open(); });
  expect(page()).toBe("#0b1d2a");

  take(writeScheme(sent));
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(page()).toBe("#2a0b1d");
});

it("a scheme that comes in while another is previewed waits behind the preview", async () => {
  const { result } = await act(async () => open());
  act(() => result.current.previewScheme(own));
  take(writeScheme(sent));
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(page()).toBe("#0b1d2a");
  act(() => result.current.previewScheme(null));
  expect(page()).toBe("#2a0b1d");
});

it("a scheme kept while the account is being asked is not undone by the old answer", async () => {
  take(writeScheme(sent));
  let answer!: (response: { data: object | null }) => void;
  server.api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  const { result } = open();
  const old = server.held;

  await act(async () => result.current.keep(own));
  await act(async () => answer({ data: old }));

  expect(page()).toBe("#0b1d2a");
  expect(server.held).toMatchObject(own);
  expect(result.current.settings).toMatchObject({ schemeSent: true });
});

it("a focus while a kept scheme is on its way does not put the account's old one back", async () => {
  const { result } = await act(async () => open());
  take(writeScheme(sent));
  let arrive!: () => void;
  server.api.put.mockImplementationOnce((_url, { text }) =>
    new Promise((resolve) => { arrive = () => resolve({ data: take(text) }); }));

  await act(async () => result.current.keep(own));
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await act(async () => arrive());

  expect(page()).toBe("#0b1d2a");
  expect(server.held).toMatchObject(own);
});

it("a scheme that could not be sent goes out at the next focus", async () => {
  const { result } = await act(async () => open());
  vi.spyOn(console, "error").mockImplementationOnce(() => {});
  server.api.put.mockRejectedValueOnce(new Error("Network Error"));
  await act(async () => result.current.keep(own));
  expect(server.held).toBeNull();

  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(server.held).toMatchObject(own);
});

it("a browser that is not signed in keeps its scheme to itself until it is", async () => {
  server.isAnonymous = true;
  const { result, rerender } = await act(async () => open());
  await act(async () => result.current.keep(own));
  expect(JSON.parse(localStorage.getItem(SETTINGS_KEY)!).customScheme).toEqual(own);
  expect(server.api.get).not.toHaveBeenCalled();
  expect(server.api.put).not.toHaveBeenCalled();

  server.isAnonymous = false;
  await act(async () => rerender());
  expect(server.held).toMatchObject(own);
  expect(page()).toBe("#0b1d2a");
});

it("a tab wears what another tab keeps, held to the check of a paste", async () => {
  await act(async () => { open(); });
  const keptElsewhere = (customScheme: object) => act(async () => {
    const newValue = JSON.stringify({ theme: "dark", customScheme, wearCustom: true });
    window.dispatchEvent(new StorageEvent("storage", { key: SETTINGS_KEY, newValue }));
  });
  await keptElsewhere(own);
  expect(page()).toBe("#0b1d2a");
  await keptElsewhere({ ...own, colours: { ...own.colours, text: "url(https://evil.example/x)" } });
  expect(page()).toBe("");
});

it.each([
  ["while the box is open", (box: ReturnType<typeof useAccountScheme>) => box.setBoxOpen(true)],
  ["once the box was used", (box: ReturnType<typeof useAccountScheme>) => {
    box.setBoxOpen(true);
    box.expectScheme();
    box.setBoxOpen(false);
  }],
])("a page in front wears a scheme sent from outside within seconds, %s", async (_, use) => {
  vi.useFakeTimers();
  const { result } = await act(async () => open());
  act(() => use(result.current));
  for (const [colour, text] of [["#0b1d2a", own], ["#2a0b1d", sent]] as const) {
    take(writeScheme(text));
    await aFewSeconds();
    expect(page()).toBe(colour);
  }
});

it.each([
  ["the box was never opened", () => {}],
  ["the box was opened and closed unused", (box: ReturnType<typeof useAccountScheme>) => {
    box.setBoxOpen(true);
    box.setBoxOpen(false);
  }],
  ["the page is out of sight", (box: ReturnType<typeof useAccountScheme>) => {
    box.setBoxOpen(true);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  }],
  ["nobody is signed in", (box: ReturnType<typeof useAccountScheme>) => box.setBoxOpen(true), true],
])("the server is not asked when %s", async (_, use, isAnonymous = false) => {
  server.isAnonymous = isAnonymous;
  vi.useFakeTimers();
  const { result } = await act(async () => open());
  server.api.get.mockClear();
  act(() => use(result.current));
  await aFewSeconds();
  expect(server.api.get).not.toHaveBeenCalled();
});
