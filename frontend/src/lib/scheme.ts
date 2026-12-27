import { contrast, readColour, type Colour } from "@/lib/colour";

/** Each colour a scheme sets, and its job. index.css derives every other variable from these. */
export const SCHEME_COLOURS = {
  background: "the page",
  surface: "cards, dialogs, menus",
  sidebar: "the document list",
  border: "hairlines, inputs",
  text: "what is read",
  "text-quiet": "captions, meta, placeholders",
  primary: "the one accent: play, links, the word being read",
  "on-primary": "text on primary",
  highlight: "hover and the selected row",
  success: "a state: it worked",
  warning: "a state: take care",
  error: "a state: it failed, or it deletes something",
  working: "audio being made",
} as const;

export type ColourName = keyof typeof SCHEME_COLOURS;
export const COLOUR_NAMES = Object.keys(SCHEME_COLOURS) as ColourName[];

export interface Scheme {
  mode: "dark" | "light";
  colours: Record<ColourName, string>;
}

export const TEXT_BACKDROPS = ["background", "surface", "sidebar"] as const;
/** The lowest contrast each text colour may have on each colour it sits on. */
export const TEXT_CONTRAST = {
  text: { least: 7, on: TEXT_BACKDROPS },
  "text-quiet": { least: 4.5, on: TEXT_BACKDROPS },
  "on-primary": { least: 4.5, on: ["primary"] },
} as const;

export const MAX_PASTE_LENGTH = 10_000;

export interface SchemeReading {
  /** Null exactly when `refused` has something in it. */
  scheme: Scheme | null;
  refused: string[];
  faint: string[];
}

const NAMES = ["mode", ...COLOUR_NAMES].sort((a, b) => b.length - a.length).join("|");
const PAIR = new RegExp(`(?<![\\w-])(?:--)?(${NAMES})\\s*:[^\\S\\n]*(?=([^\\n;{}]{0,200}))`, "gi");
const COLOUR_VALUE = new RegExp(
  `^(#[\\da-f]+|[a-z]+\\([^()]*\\))\\s*(?:$|,|//|(?:--)?(?:${NAMES})\\s*:)`,
  "i",
);
const MODE_VALUE = new RegExp(`^(dark|light)\\s*(?:$|,|//|(?:--)?(?:${NAMES})\\s*:)`, "i");

/**
 * Finds a scheme's `name: value` pairs wherever they stand in the text.
 * As in CSS, the last readable value of a name counts.
 */
export function readScheme(text: string): SchemeReading {
  if (text.length > MAX_PASTE_LENGTH) {
    return refuse([`This text is longer than ${MAX_PASTE_LENGTH.toLocaleString("en")} characters. Answer with the scheme alone.`]);
  }

  const plain = text.replace(/\/\*[^]*?\*\//g, " ").replace(/["'`*]/g, " ");
  let mode: Scheme["mode"] | undefined;
  const colours = new Map<ColourName, Colour>();
  const unread = new Map<string, string>();

  for (const [, rawName, rawValue] of plain.matchAll(PAIR)) {
    const name = rawName.toLowerCase();
    const value = rawValue.trim();
    if (!value) continue;
    if (name === "mode") {
      const read = MODE_VALUE.exec(value);
      if (read) mode = read[1].toLowerCase() as Scheme["mode"];
      else unread.set(name, `\`mode: ${shorten(value)}\` has to be \`mode: dark\` or \`mode: light\`.`);
      continue;
    }
    const colour = readColour(COLOUR_VALUE.exec(value)?.[1] ?? "");
    if (colour === "see-through") {
      unread.set(name, `\`${name}: ${shorten(value)}\` is see-through. It has to be a solid colour, without alpha.`);
    } else if (colour) {
      colours.set(name as ColourName, colour);
    } else {
      unread.set(name, `\`${name}: ${shorten(value)}\` could not be read. A colour is hex, rgb(), hsl() or oklch() with plain numbers in it.`);
    }
  }

  if (!mode && colours.size === 0 && unread.size === 0) {
    return refuse(["There is no scheme in this text. A scheme is lines like `background: #1a1a1a`."]);
  }

  const lacking = ["mode", ...COLOUR_NAMES].filter((name) =>
    name === "mode" ? !mode : !colours.has(name as ColourName),
  );
  if (!mode || lacking.length > 0) {
    const missing = lacking.filter((name) => !unread.has(name)).map((name) => `\`${name}\``);
    return refuse([
      ...lacking.flatMap((name) => unread.get(name) ?? []),
      ...(missing.length > 0 ? [`Missing: ${missing.join(", ")}.`] : []),
    ]);
  }

  return {
    scheme: {
      mode,
      colours: Object.fromEntries(COLOUR_NAMES.map((name) => [name, colours.get(name)!.css])) as Scheme["colours"],
    },
    refused: [],
    faint: findFaint(colours),
  };
}

/** Holds a value from storage to the same check as a paste. */
export function checkScheme(value: unknown): Scheme | null {
  const { mode, colours } = (value ?? {}) as { mode?: unknown; colours?: Record<string, unknown> };
  if (mode !== "dark" && mode !== "light") return null;
  const checked = COLOUR_NAMES.map((name) => {
    const stored = colours?.[name];
    const colour = typeof stored === "string" ? readColour(stored) : null;
    return [name, colour && colour !== "see-through" ? colour.css : null];
  });
  if (checked.some(([, colour]) => colour === null)) return null;
  return { mode, colours: Object.fromEntries(checked) };
}

export function sameScheme(a: Scheme | null, b: Scheme | null): boolean {
  if (!a || !b) return a === b;
  return a.mode === b.mode && COLOUR_NAMES.every((name) => a.colours[name] === b.colours[name]);
}

/** The scheme in the format readScheme takes. */
export function writeScheme({ mode, colours }: Scheme): string {
  return [`mode: ${mode}`, ...COLOUR_NAMES.map((name) => `${name}: ${colours[name]}`)].join("\n");
}

function findFaint(colours: Map<ColourName, Colour>): string[] {
  return Object.entries(TEXT_CONTRAST).flatMap(([name, { least, on }]) =>
    on.flatMap((backdrop) => {
      const ratio = contrast(colours.get(name as ColourName)!, colours.get(backdrop)!);
      if (ratio >= least) return [];
      // Rounded down, so a miss never reads as the ratio it missed.
      const shown = (Math.floor(ratio * 10) / 10).toFixed(1);
      return [`\`${name}\` is faint on \`${backdrop}\`: ${shown}:1, where at least ${least}:1 reads well.`];
    }),
  );
}

function refuse(refused: string[]): SchemeReading {
  return { scheme: null, refused, faint: [] };
}

function shorten(value: string): string {
  return value.length > 40 ? `${value.slice(0, 40)}…` : value;
}
