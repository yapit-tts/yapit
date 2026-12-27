import { loadSettings } from "@/lib/settings";
import { wearScheme, wornScheme } from "@/lib/wearScheme";

wearScheme(
  document.documentElement,
  wornScheme(loadSettings(), window.matchMedia("(prefers-color-scheme: dark)").matches),
);
