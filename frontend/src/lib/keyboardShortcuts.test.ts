import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { trackKeysShown } from "./keyboardShortcuts";

const root = document.documentElement;
const shown = () => root.hasAttribute("data-keys-shown");
const key = (type: "keydown" | "keyup", key: string, init: KeyboardEventInit = {}) => {
  const e = new KeyboardEvent(type, { key, cancelable: true, ...init });
  window.dispatchEvent(e);
  return e;
};

describe("trackKeysShown, Alt", () => {
  let stop: () => void;
  beforeEach(() => { stop = trackKeysShown("Control"); });
  afterEach(() => { stop(); root.removeAttribute("data-keys-shown"); });

  it("shows the keys at once while Alt alone is held, and hides them on release", () => {
    key("keydown", "Alt", { altKey: true });
    expect(shown()).toBe(true);
    key("keyup", "Alt");
    expect(shown()).toBe(false);
  });

  it("hides the keys when another key joins Alt, and keeps them hidden while Alt stays down", () => {
    key("keydown", "Alt", { altKey: true });
    key("keydown", "f", { altKey: true });
    expect(shown()).toBe(false);
    key("keydown", "Alt", { altKey: true, repeat: true });
    expect(shown()).toBe(false);
  });

  it("shows no keys for Alt pressed with Ctrl, Cmd or Shift", () => {
    for (const mod of ["ctrlKey", "metaKey", "shiftKey"] as const) {
      key("keydown", "Alt", { altKey: true, [mod]: true });
      expect(shown(), mod).toBe(false);
    }
  });

  it("hides the keys when the window loses focus", () => {
    key("keydown", "Alt", { altKey: true });
    window.dispatchEvent(new Event("blur"));
    expect(shown()).toBe(false);
  });

  it("leaves the browser's Alt combinations alone", () => {
    expect(key("keydown", "Alt", { altKey: true }).defaultPrevented).toBe(false);
    expect(key("keydown", "d", { altKey: true }).defaultPrevented).toBe(false);
  });
});

describe.each([
  ["Ctrl", "Control", "ctrlKey", "c"],
  ["Cmd on a Mac", "Meta", "metaKey", "c"],
] as const)("trackKeysShown, %s", (_, holdKey, flag, other) => {
  let stop: () => void;
  const press = () => key("keydown", holdKey, { [flag]: true });
  beforeEach(() => { vi.useFakeTimers(); stop = trackKeysShown(holdKey); });
  afterEach(() => { stop(); vi.useRealTimers(); root.removeAttribute("data-keys-shown"); });

  it("shows the keys once it has been held alone for 400 ms, and hides them on release", () => {
    press();
    vi.advanceTimersByTime(399);
    expect(shown()).toBe(false);
    vi.advanceTimersByTime(1);
    expect(shown()).toBe(true);
    key("keyup", holdKey);
    expect(shown()).toBe(false);
  });

  it("never shows the keys for a combination pressed within the 400 ms", () => {
    press();
    vi.advanceTimersByTime(100);
    key("keydown", other, { [flag]: true });
    vi.advanceTimersByTime(1000);
    expect(shown()).toBe(false);
  });

  it("never shows the keys when the pointer is pressed while it is down", () => {
    press();
    window.dispatchEvent(new Event("pointerdown"));
    vi.advanceTimersByTime(1000);
    expect(shown()).toBe(false);
  });

  it("keeps counting from the first press while the key repeats", () => {
    press();
    vi.advanceTimersByTime(300);
    key("keydown", holdKey, { [flag]: true, repeat: true });
    vi.advanceTimersByTime(100);
    expect(shown()).toBe(true);
  });

  it("hides the keys when another key joins after they show", () => {
    press();
    vi.advanceTimersByTime(400);
    key("keydown", other, { [flag]: true });
    expect(shown()).toBe(false);
  });

  it("leaves the browser's combinations alone", () => {
    expect(press().defaultPrevented).toBe(false);
    expect(key("keydown", other, { [flag]: true }).defaultPrevented).toBe(false);
  });
});

describe("trackKeysShown off a Mac", () => {
  it("shows no keys for Cmd held alone", () => {
    vi.useFakeTimers();
    const stop = trackKeysShown("Control");
    key("keydown", "Meta", { metaKey: true });
    vi.advanceTimersByTime(1000);
    expect(shown()).toBe(false);
    stop();
    vi.useRealTimers();
  });
});
