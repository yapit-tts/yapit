import customThemeFilm from "@/assets/whats-new/custom-theme.mp4";
import customThemeStill from "@/assets/whats-new/custom-theme.webp";
import threeThemes from "@/assets/whats-new/three-themes.webp";

type Instance = "yapit.md" | "selfhost";

interface Picture {
  src: string;
  width: number;
  height: number;
}

export interface NewsEntry {
  /** ISO date, later than that of every entry under it: what a reader has seen is kept as a date. */
  date: string;
  title: string;
  /** One to three sentences on what a reader can do now. */
  text: string;
  /** `to` as a router link takes it; one that starts with `?` opens on the page the reader is on. */
  link?: { label: string; to: string };
  /** Silent, and shown by its still until it plays. `alt` says what happens in it. */
  film?: Picture & { still: string; alt: string };
  /** For an entry worth showing off: a card on the start page, with one line and a picture of what it is about. */
  banner?: { text: string; picture: Picture };
  /** Where the news is true, if not everywhere. */
  only?: Instance;
}

/** What readers can do that they could not before, newest first. AGENTS.md says what earns an entry. */
export const ENTRIES: NewsEntry[] = [
  {
    date: "2026-12-27",
    title: "Custom themes",
    text: "Copy the prompt from the settings into any AI, tell it what you like, and paste its answer back. Yapit takes on those colours, and they follow your account to every device. A coding agent like Claude Code puts them on for you, as you see here.",
    link: { label: "Make a theme", to: "?settings=custom-theme" },
    banner: { text: "Make your own theme", picture: { src: threeThemes, width: 640, height: 400 } },
    film: {
      src: customThemeFilm,
      still: customThemeStill,
      alt: "The prompt is copied from Yapit's settings and pasted into Claude Code. It asks what the reader likes, they answer, and the page beside it takes on the new colours; asked for a bit warmer, it changes once more.",
      width: 1696,
      height: 1048,
    },
  },
  {
    date: "2026-11-24",
    title: "Books as audio files",
    text: "Save a document, or only some of its sections, as one audio file with chapters, and listen to it in any player. The audio button at the top of a document starts it. It needs a cloud voice, and you can close the page while the audio is made.",
  },
];

export function newsFor(instance: Instance, entries: NewsEntry[]): NewsEntry[] {
  return entries.filter(({ only }) => only === undefined || only === instance);
}

export const NEWS = newsFor(import.meta.env.VITE_SITE_URL ? "yapit.md" : "selfhost", ENTRIES);
