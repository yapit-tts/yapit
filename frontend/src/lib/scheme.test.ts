import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { contrast, readColour, type Colour } from "./colour";
import { checkScheme, readScheme, writeScheme, type SchemeReading } from "./scheme";
import { EXAMPLE_SCHEME, SCHEME_PROMPT } from "./schemePrompt";

const ANSWER = `mode: light
background: #ffffff
surface: #fafafa
sidebar: rgb(245, 245, 245)
border: hsl(210, 10%, 80%)
text: #111
text-quiet: oklch(45% 0.01 250)
primary: #0055AA
on-primary: #fff
highlight: rgb(94% 94% 94%)
success: #060
warning: hsl(40deg 90% 30%)
error: #b00020
working: oklch(0.8 0.12 90)`;

const COLOURS = {
  background: "#ffffff",
  surface: "#fafafa",
  sidebar: "rgb(245 245 245)",
  border: "hsl(210 10% 80%)",
  text: "#111111",
  "text-quiet": "oklch(0.45 0.01 250)",
  primary: "#0055aa",
  "on-primary": "#ffffff",
  highlight: "rgb(239.7 239.7 239.7)",
  success: "#006600",
  warning: "hsl(40 90% 30%)",
  error: "#b00020",
  working: "oklch(0.8 0.12 90)",
};

describe("the box and the server read a text alike", () => {
  const cases = JSON.parse(readFileSync("../tests/fixtures/scheme_readings.json", "utf8")) as
    { name: string; text: string; reading: SchemeReading }[];
  it.each(cases.map(({ name, text, reading }) => [name, text, reading] as const))("%s", (_, text, reading) => {
    expect(readScheme(text)).toEqual(reading);
  });
});

it("a text over the length limit is refused", () => {
  expect(readScheme(ANSWER + " ".repeat(1e6))).toEqual({
    scheme: null,
    refused: ["This text is longer than 10,000 characters. Answer with the theme alone."],
    faint: [],
  });
});

it("contrast agrees across the ways to write a colour", () => {
  const white = readColour("#fff") as Colour;
  // One red, as https://www.w3.org/TR/css-color-4/ and the browsers convert it.
  for (const red of ["#f00", "rgb(255 0 0)", "hsl(0 100% 50%)", "oklch(0.62796 0.25768 29.234)"]) {
    expect(contrast(readColour(red) as Colour, white)).toBeCloseTo(3.998, 2);
  }
});

describe("what storage gives back", () => {
  const stored = { mode: "light", colours: COLOURS };

  it("passes when it is what was kept", () => {
    expect(checkScheme(JSON.parse(JSON.stringify(readScheme(ANSWER).scheme)))).toEqual(stored);
  });

  it("is held to the check of a paste", () => {
    for (const value of [
      null,
      "text",
      { ...stored, mode: "dark theme-x" },
      { mode: "light" },
      { mode: "light", colours: null },
      { ...stored, colours: { ...COLOURS, surface: "url(https://evil.example/x)" } },
      { ...stored, colours: { ...COLOURS, surface: 5 } },
      { ...stored, colours: { ...COLOURS, surface: "#ffffff80" } },
    ]) {
      expect(checkScheme(value)).toBeNull();
    }
  });

  // A number search in quadratic time runs this test out of time.
  it("refuses a colour of any length at once", () => {
    const long = `rgb(${"1".repeat(100_000)}x 0 0)`;
    expect(checkScheme({ mode: "light", colours: { ...COLOURS, text: long } })).toBeNull();
  });

  it("loses names off the table", () => {
    expect(checkScheme({ ...stored, colours: { ...COLOURS, radius: "#fff" } })).toEqual(stored);
  });
});

describe("the prompt", () => {
  it("shows an example that passes the check without a warning", () => {
    const example = /```\n([^]*?)```/.exec(SCHEME_PROMPT)![1];
    expect(readScheme(example)).toMatchObject({ refused: [], faint: [] });
  });

  it("tells an agent with a shell the command, to ask for the token and to keep it to itself, and holds none", () => {
    expect(SCHEME_PROMPT).toContain("yapit@latest set-theme");
    expect(SCHEME_PROMPT).toContain("YAPIT_TOKEN");
    expect(SCHEME_PROMPT).toMatch(/ask me for a token.*never print it/);
    expect(SCHEME_PROMPT).not.toMatch(/yapit_|Bearer|@(?!latest)/);
  });

  it("shows Charcoal as index.css has it", () => {
    const css = readFileSync("src/index.css", "utf8");
    const charcoal = /\.dark:not\(\[class\*="theme-"\]\) \{([^}]*)\}/.exec(css)![1];
    expect(readScheme(`mode: dark\n${charcoal}`)).toEqual(readScheme(writeScheme(EXAMPLE_SCHEME)));
  });
});
