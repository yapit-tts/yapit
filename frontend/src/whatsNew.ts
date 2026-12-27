import type { ComponentType } from "react";
import { PaintChips } from "@/components/paintChips";

type Instance = "yapit.md" | "selfhost";

export interface NewsEntry {
  /** ISO date, later than that of every entry under it: what a reader has seen is kept as a date. */
  date: string;
  title: string;
  /** One to three sentences on what a reader can do now. */
  text: string;
  /** `to` as a router link takes it; one that starts with `?` opens on the page the reader is on. */
  link?: { label: string; to: string };
  picture?: { src: string; alt: string; width: number; height: number };
  /** For an entry worth showing off: a line of its own at the foot of the page, beside a drawing of what it is about. */
  banner?: { text: string; action: string; Drawing: ComponentType<{ className: string }> };
  /** Where the news is true, if not everywhere. */
  only?: Instance;
}

/** What readers can do that they could not before, newest first. AGENTS.md says what earns an entry. */
export const ENTRIES: NewsEntry[] = [
  {
    date: "2026-12-27",
    title: "A colour scheme of your own",
    text: "Copy the prompt from the settings into any AI, tell it what you like, and paste its answer back. Yapit takes on those colours, and they follow your account to every device.",
    link: { label: "Make a scheme", to: "?settings=custom-scheme" },
    banner: { text: "Dress Yapit in your own colours", action: "Show me", Drawing: PaintChips },
    picture: {
      src: "/whats-new/custom-scheme.jpg",
      alt: "A document in Yapit in deep blue with cream text, the paragraph being read marked in coral",
      width: 1344,
      height: 756,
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
