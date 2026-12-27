import { beforeEach, describe, expect, it } from "vitest";
import { readSettings } from "./settings";
import { EXAMPLE_SCHEME } from "./schemePrompt";
import { wearScheme, wornScheme } from "./wearScheme";

const stored = (settings: object) => readSettings(JSON.stringify(settings));
const dark = { ...EXAMPLE_SCHEME, colours: { ...EXAMPLE_SCHEME.colours, background: "#0b1d2a" } };
const light = { ...dark, mode: "light" as const };

describe("which scheme shows", () => {
  it.each([
    ["system follows the system out of a dark custom scheme", { customScheme: dark, wearCustom: true, theme: "system" }, false, "light"],
    ["and back into it", { customScheme: dark, wearCustom: true, theme: "system" }, true, dark],
    ["a light custom scheme leaves the dark theme alone", { customScheme: light, wearCustom: true, theme: "system", darkTheme: "dusk" }, true, "dusk"],
    ["a light custom scheme under light", { customScheme: light, wearCustom: true, theme: "light" }, true, light],
    ["a kept scheme that is not worn", { customScheme: dark, wearCustom: false, theme: "dark" }, false, "default"],
    ["storage without a custom scheme", { theme: "dark", darkTheme: "lavender" }, false, "lavender"],
    ["a stored scheme that fails the check", { customScheme: { ...dark, colours: { ...dark.colours, text: "url(x)" } }, wearCustom: true, theme: "dark" }, false, "default"],
    ["stored themes that do not exist", { theme: "dark x", darkTheme: "a b" }, true, "default"],
  ])("%s", (_, settings, systemDark, worn) => {
    const shown = wornScheme(stored(settings), systemDark);
    if (typeof worn === "string") expect(shown).toBe(worn);
    else expect(shown).toMatchObject({ mode: worn.mode, colours: { background: "#0b1d2a" } });
  });

  it("survives storage that is not JSON", () => {
    expect(wornScheme(readSettings("<script>"), true)).toBe("default");
  });
});

describe("wearing a scheme", () => {
  const root = document.documentElement;
  beforeEach(() => {
    root.className = "";
    root.removeAttribute("style");
  });

  it("a built-in scheme takes every trace of a custom one off", () => {
    root.style.setProperty("--playbar-height", "80px");
    wearScheme(root, dark);
    expect([...root.classList].sort()).toEqual(["dark", "theme-custom"]);
    expect(root.style.getPropertyValue("--background")).toBe("#0b1d2a");
    expect(root.style).toHaveLength(14);

    wearScheme(root, "dusk");
    expect([...root.classList].sort()).toEqual(["dark", "theme-dusk"]);
    expect(root.style.cssText).toBe("--playbar-height: 80px;");

    wearScheme(root, "light");
    expect([...root.classList]).toEqual([]);
  });
});
