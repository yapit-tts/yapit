import {
  useState,
  useEffect,
  useCallback,
  useContext,
  useSyncExternalStore,
  createContext,
  ReactNode,
} from "react";
import type { Scheme } from "@/lib/scheme";
import { SETTINGS_KEY, loadSettings, readSettings, type AppSettings } from "@/lib/settings";
import { resolveTheme, wearScheme, wornScheme } from "@/lib/wearScheme";

export type { AppSettings, ContentWidth, ScrollPosition, Theme, DarkTheme } from "@/lib/settings";

function saveSettings(settings: AppSettings): void {
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
  } catch (e) {
    console.warn("Failed to save settings:", e);
  }
}

const SYSTEM_DARK = "(prefers-color-scheme: dark)";

function subscribeSystemDark(onChange: () => void) {
  const mq = window.matchMedia(SYSTEM_DARK);
  mq.addEventListener("change", onChange);
  return () => mq.removeEventListener("change", onChange);
}

export function useSystemDark(): boolean {
  return useSyncExternalStore(subscribeSystemDark, () => window.matchMedia(SYSTEM_DARK).matches);
}

interface SettingsContextValue {
  settings: AppSettings;
  /** Choosing a theme or scheme ends a preview, unless `endPreview` is false. */
  setSettings: (updates: Partial<AppSettings>, options?: { endPreview: boolean }) => void;
  /** Shows a scheme in this tab without keeping it; null ends that. */
  previewScheme: (scheme: Scheme | null) => void;
  isPreviewing: boolean;
}

const SettingsContext = createContext<SettingsContextValue | null>(null);

export function SettingsProvider({ children }: { children: ReactNode }) {
  const [settings, setSettingsState] = useState<AppSettings>(loadSettings);
  const [preview, previewScheme] = useState<Scheme | null>(null);
  const systemDark = useSystemDark();

  // Sync across tabs
  useEffect(() => {
    const handler = (e: StorageEvent) => {
      if (e.key === SETTINGS_KEY && e.newValue) {
        setSettingsState(readSettings(e.newValue));
      }
    };
    window.addEventListener("storage", handler);
    return () => window.removeEventListener("storage", handler);
  }, []);

  useEffect(() => {
    wearScheme(document.documentElement, preview ?? wornScheme(settings, systemDark));
  }, [preview, settings, systemDark]);

  const setSettings = useCallback((updates: Partial<AppSettings>, { endPreview } = { endPreview: true }) => {
    if (endPreview && (updates.theme || updates.darkTheme || updates.wearCustom !== undefined)) previewScheme(null);
    setSettingsState((prev) => {
      const next = { ...prev, ...updates };
      saveSettings(next);
      return next;
    });
  }, []);

  return (
    <SettingsContext.Provider value={{ settings, setSettings, previewScheme, isPreviewing: preview !== null }}>
      {children}
    </SettingsContext.Provider>
  );
}

export function useSettings() {
  const context = useContext(SettingsContext);
  if (!context) {
    throw new Error("useSettings must be used within a SettingsProvider");
  }
  return context;
}

/** Whether the settings show a dark scheme; a preview does not count. */
export function useIsDark(): boolean {
  const { settings } = useSettings();
  return resolveTheme(settings.theme, useSystemDark());
}
