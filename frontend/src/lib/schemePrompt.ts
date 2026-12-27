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

export const SCHEME_PROMPT = `Write me a colour scheme for Yapit, an app that reads documents aloud and marks the word it is reading.

First ask me what I like: dark or light, colours or moods I am drawn to, a place, a picture or another app's theme to start from. Wait for my answer, then write the scheme.

A scheme sets its mode, dark or light, and these colours:

| name | job |
| --- | --- |
${COLOUR_NAMES.map((name) => `| ${name} | ${SCHEME_COLOURS[name]} |`).join("\n")}

Contrast, as WCAG measures it:
- text: at least ${TEXT_CONTRAST.text.least}:1 on ${backdrops}
- text-quiet: at least ${TEXT_CONTRAST["text-quiet"].least}:1 on ${backdrops}
- on-primary: at least ${TEXT_CONTRAST["on-primary"].least}:1 on primary
- surface, sidebar and highlight stay close to background, each still just distinguishable from it

This is one of Yapit's own schemes, in the format to answer in:

\`\`\`
${writeScheme(EXAMPLE_SCHEME)}
\`\`\`

Answer with one code block like it: the mode and every name in the table, one per line. Each colour is hex, rgb(), hsl() or oklch() with plain numbers and no transparency, with nothing after it on the line. Leave out var(), calc(), gradients and colour names.

I will paste your answer into Yapit. If it reports a problem, I will send you what it says; answer with the whole scheme again.

If you can run shell commands, send the scheme yourself instead of answering with it. Write it to a file, then run:

\`\`\`
uvx yapit@latest set-scheme scheme.txt
\`\`\`

It signs in with an API token that it reads from the environment variable YAPIT_TOKEN. I make the token in Yapit's account settings and set the variable myself: never ask me to paste it here. For a self-hosted Yapit, YAPIT_BASE_URL holds its address. If the command refuses the scheme, correct what it names and run it again. If it cannot send for any other reason, tell me what it said and answer with the code block.
`;
