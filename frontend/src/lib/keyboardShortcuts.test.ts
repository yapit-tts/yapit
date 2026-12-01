import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { trackKeysShown } from "./keyboardShortcuts";

const root = document.documentElement;
const shown = () => root.hasAttribute("data-keys-shown");
const key = (type: "keydown" | "keyup", key: string, init: KeyboardEventInit = {}) => {
  const e = new KeyboardEvent(type, { key, cancelable: true, ...init });
  window.dispatchEvent(e);
  return e;
};

describe.each([
  ["Ctrl", "Control", "ctrlKey", "metaKey", "c"],
  ["Cmd on a Mac", "Meta", "metaKey", "ctrlKey", "c"],
] as const)("trackKeysShown, %s", (_, holdKey, flag, otherModifier, other) => {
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

  it("hides the keys when the window loses focus", () => {
    press();
    vi.advanceTimersByTime(400);
    window.dispatchEvent(new Event("blur"));
    expect(shown()).toBe(false);
  });

  it("never shows the keys when it is held with another modifier", () => {
    for (const mod of ["altKey", "shiftKey", otherModifier] as const) {
      key("keydown", holdKey, { [flag]: true, [mod]: true });
      vi.advanceTimersByTime(1000);
      expect(shown(), mod).toBe(false);
      key("keyup", holdKey);
    }
  });

  it("leaves the browser's combinations alone", () => {
    expect(press().defaultPrevented).toBe(false);
    expect(key("keydown", other, { [flag]: true }).defaultPrevented).toBe(false);
  });
});

describe("trackKeysShown, other keys", () => {
  it("shows no keys for Alt held alone", () => {
    vi.useFakeTimers();
    const stop = trackKeysShown("Control");
    key("keydown", "Alt", { altKey: true });
    vi.advanceTimersByTime(1000);
    expect(shown()).toBe(false);
    stop();
    vi.useRealTimers();
  });

  it("shows no keys for Cmd held alone off a Mac", () => {
    vi.useFakeTimers();
    const stop = trackKeysShown("Control");
    key("keydown", "Meta", { metaKey: true });
    vi.advanceTimersByTime(1000);
    expect(shown()).toBe(false);
    stop();
    vi.useRealTimers();
  });
});
