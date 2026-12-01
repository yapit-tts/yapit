import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { trackAltHeld } from "./keyboardShortcuts";

describe("trackAltHeld", () => {
  let stop: () => void;
  const root = document.documentElement;
  const held = () => root.hasAttribute("data-alt-held");
  const key = (type: "keydown" | "keyup", key: string, init: KeyboardEventInit = {}) => {
    const e = new KeyboardEvent(type, { key, cancelable: true, ...init });
    window.dispatchEvent(e);
    return e;
  };

  beforeEach(() => { stop = trackAltHeld(); });
  afterEach(() => { stop(); root.removeAttribute("data-alt-held"); });

  it("shows the chips while Alt alone is held and hides them on release", () => {
    key("keydown", "Alt", { altKey: true });
    expect(held()).toBe(true);
    key("keyup", "Alt");
    expect(held()).toBe(false);
  });

  it("hides the chips when another key joins Alt, and keeps them hidden while Alt stays down", () => {
    key("keydown", "Alt", { altKey: true });
    key("keydown", "f", { altKey: true });
    expect(held()).toBe(false);
    key("keydown", "Alt", { altKey: true, repeat: true });
    expect(held()).toBe(false);
  });

  it("shows no chips for Alt pressed with Ctrl, Cmd or Shift", () => {
    for (const mod of ["ctrlKey", "metaKey", "shiftKey"] as const) {
      key("keydown", "Alt", { altKey: true, [mod]: true });
      expect(held(), mod).toBe(false);
    }
  });

  it("hides the chips when the window loses focus", () => {
    key("keydown", "Alt", { altKey: true });
    window.dispatchEvent(new Event("blur"));
    expect(held()).toBe(false);
  });

  it("leaves the browser's Alt combinations alone", () => {
    expect(key("keydown", "Alt", { altKey: true }).defaultPrevented).toBe(false);
    expect(key("keydown", "d", { altKey: true }).defaultPrevented).toBe(false);
  });
});
