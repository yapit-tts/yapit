import {
  COLOUR_NAMES,
  SCHEME_COLOURS,
  TEXT_BACKDROPS,
  TEXT_CONTRAST,
  writeScheme,
  type Scheme,
} from "@/lib/scheme";

/** Charcoal as index.css has it. */
export const EXAMPLE_SCHEME: Scheme = {
  mode: "dark",
  colours: {
    background: "oklch(0.13 0.006 70)",
    surface: "oklch(0.18 0.006 68)",
    sidebar: "oklch(0.15 0.006 70)",
    border: "oklch(0.38 0.010 72)",
    text: "oklch(0.92 0.025 80)",
    "text-quiet": "oklch(0.65 0.012 70)",
    primary: "oklch(0.63 0.11 140)",
    "on-primary": "oklch(0.13 0.006 70)",
    highlight: "oklch(0.20 0.008 70)",
    success: "oklch(0.63 0.12 145)",
    warning: "oklch(0.70 0.10 80)",
    error: "oklch(0.60 0.20 27.325)",
    working: "oklch(0.70 0.11 80)",
  },
};

const backdrops = `${TEXT_BACKDROPS.slice(0, -1).join(", ")} and ${TEXT_BACKDROPS.at(-1)}`;

export const SCHEME_PROMPT = `Write me a colour theme for Yapit, an app that reads documents aloud and marks the word it is reading.

First ask me, in a few lines, what I like: dark or light, colours or moods I am drawn to, a place, a picture or another app's theme to start from. Wait for my answer, then write the theme.

A theme sets its mode, dark or light, and these colours:

| name | job |
| --- | --- |
${COLOUR_NAMES.map((name) => `| ${name} | ${SCHEME_COLOURS[name]} |`).join("\n")}

Contrast, as WCAG measures it:
- text: at least ${TEXT_CONTRAST.text.least}:1 on ${backdrops}
- text-quiet: at least ${TEXT_CONTRAST["text-quiet"].least}:1 on ${backdrops}
- on-primary: at least ${TEXT_CONTRAST["on-primary"].least}:1 on primary
- surface, sidebar and highlight stay close to background, each still just distinguishable from it

The paragraph being read is marked with primary laid thinly over background, so choose the two to mix into a clean colour: hues near each other do, while orange over navy turns brown.

This is one of Yapit's own themes, in the format to answer in:

\`\`\`
${writeScheme(EXAMPLE_SCHEME)}
\`\`\`

Answer with one code block like it: the mode and every name in the table, one per line. Each colour is hex, rgb(), hsl() or oklch() with plain numbers and no transparency, with nothing after it on the line. Leave out var(), calc(), gradients and colour names.

I will paste your answer into Yapit. If it reports a problem, I will send you what it says; answer with the whole theme again.

If you can run shell commands, put the theme on yourself instead of answering with it. Yapit has a command line for that: write the theme to a file, then run

\`\`\`
uvx yapit@latest set-theme theme.txt
\`\`\`

The command measures the contrasts above and names each one that falls short, so leave the measuring to it. uvx comes with uv (https://docs.astral.sh/uv). If it is missing, ask me before you install it.

The command takes an API token from the environment variable YAPIT_TOKEN. If that is not set, ask me for a token: I make it on Yapit's account page, under API tokens. Hand it over in that variable and nowhere else: never print it, repeat it to me or write it to a file. If I run Yapit on a server of my own, ask me for its address and set YAPIT_BASE_URL to it; one without accounts needs no token.

The Yapit page I have open changes a few seconds after each run. If you can take screenshots, look at the page: is the text easy to read, does the marked word stand out, do the colours fit what I asked for? If you cannot see it, ask me how it looks. Change what is off and run the command again, until I am happy with it.

If the command refuses the theme, correct what it names and run it again. If it cannot send for any other reason, tell me what it said and answer with the code block.
`;
