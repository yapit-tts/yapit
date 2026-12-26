import { checkScheme, type Scheme } from "@/lib/scheme";

const THEMES = ["light", "dark", "system"] as const;
export const DARK_THEMES = ["default", "dusk", "lavender"] as const;

export type ContentWidth = "narrow" | "medium" | "wide" | "full";
export type ScrollPosition = "top" | "center" | "bottom";
export type Theme = (typeof THEMES)[number];
export type DarkTheme = (typeof DARK_THEMES)[number];

export interface AppSettings {
  scrollOnRestore: boolean;
  liveScrollTracking: boolean;
  bionicReading: boolean;
  contentWidth: ContentWidth;
  scrollPosition: ScrollPosition;
  theme: Theme;
  darkTheme: DarkTheme;
  customScheme: Scheme | null;
  /** Whether customScheme takes the built-in scheme's place while its mode is showing. */
  wearCustom: boolean;
  /** Whether the account holds customScheme; false for one kept while signed out or not yet sent. */
  schemeSent: boolean;
  /** Which of the account's schemes this browser took or sent last, by the server's set_at. */
  schemeSetAt: string | null;
  /** This browser's own scheme, from before the account's took its place. */
  earlierScheme: Scheme | null;
}

export const SETTINGS_KEY = "yapit-settings";

const defaultSettings: AppSettings = {
  scrollOnRestore: true,
  liveScrollTracking: true,
  bionicReading: false,
  contentWidth: "medium",
  scrollPosition: "top",
  theme: "system",
  darkTheme: "default",
  customScheme: null,
  wearCustom: false,
  schemeSent: false,
  schemeSetAt: null,
  earlierScheme: null,
};

export function readSettings(stored: string | null): AppSettings {
  try {
    const settings = { ...defaultSettings, ...JSON.parse(stored ?? "{}") };
    return {
      ...settings,
      theme: THEMES.includes(settings.theme) ? settings.theme : defaultSettings.theme,
      darkTheme: DARK_THEMES.includes(settings.darkTheme) ? settings.darkTheme : defaultSettings.darkTheme,
      customScheme: checkScheme(settings.customScheme),
      wearCustom: settings.wearCustom === true,
      schemeSent: settings.schemeSent === true,
      schemeSetAt: typeof settings.schemeSetAt === "string" ? settings.schemeSetAt : null,
      earlierScheme: checkScheme(settings.earlierScheme),
    };
  } catch (e) {
    console.warn("Failed to read settings:", e);
    return defaultSettings;
  }
}

export function loadSettings(): AppSettings {
  try {
    return readSettings(localStorage.getItem(SETTINGS_KEY));
  } catch (e) {
    console.warn("Failed to load settings:", e);
    return defaultSettings;
  }
}
