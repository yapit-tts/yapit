import { COLOUR_NAMES, sameScheme, type Scheme } from "@/lib/scheme";
import { DARK_THEMES, type AppSettings, type DarkTheme, type Theme } from "@/lib/settings";

type Worn = "light" | DarkTheme | Scheme;

export function resolveTheme(theme: Theme, systemDark: boolean): boolean {
  return theme === "system" ? systemDark : theme === "dark";
}

export function wornScheme(settings: AppSettings, systemDark: boolean): Worn {
  const dark = resolveTheme(settings.theme, systemDark);
  const { customScheme, wearCustom } = settings;
  if (wearCustom && customScheme?.mode === (dark ? "dark" : "light")) return customScheme;
  return dark ? settings.darkTheme : "light";
}

/** The settings that put a custom scheme on, in a theme that shows its mode. */
export function puttingOn(scheme: Scheme, { theme, earlierScheme }: AppSettings, systemDark: boolean) {
  const showsItsMode = resolveTheme(theme, systemDark) === (scheme.mode === "dark");
  return {
    customScheme: scheme,
    wearCustom: true,
    theme: showsItsMode ? theme : scheme.mode,
    earlierScheme: sameScheme(earlierScheme, scheme) ? null : earlierScheme,
  };
}

export function wearScheme(root: HTMLElement, worn: Worn): void {
  const custom = typeof worn === "string" ? null : worn;
  root.classList.toggle("dark", custom ? custom.mode === "dark" : worn !== "light");
  root.classList.toggle("theme-custom", custom !== null);
  for (const theme of DARK_THEMES) {
    root.classList.toggle(`theme-${theme}`, theme === worn && theme !== "default");
  }
  for (const name of COLOUR_NAMES) {
    if (custom) root.style.setProperty(`--${name}`, custom.colours[name]);
    else root.style.removeProperty(`--${name}`);
  }
}
