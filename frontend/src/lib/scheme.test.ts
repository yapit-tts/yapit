import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { contrast, readColour, type Colour } from "./colour";
import { COLOUR_NAMES, checkScheme, readScheme, writeScheme, type SchemeReading } from "./scheme";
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

const withLine = (name: string, value: string) =>
  ANSWER.replace(new RegExp(`^${name}: .*$`, "m"), `${name}: ${value}`);

describe("a scheme is read wherever its pairs stand", () => {
  const lines = ANSWER.split("\n");
  const shapes: [string, string][] = [
    ["bare lines", ANSWER],
    ["Windows line ends", lines.join("\r\n")],
    ["a chat answer around a code fence", `Here is a calm one.\n\nThe background: warm paper.\n\n\`\`\`yaml\n${ANSWER}\n\`\`\`\n\nThe primary: a deep blue.`],
    ["a :root block with comments", `:root {\n${lines.map((l) => `  --${l}; /* text: #f00 */`).join("\n")}\n}`],
    ["one line", lines.join("; ")],
    ["one line, spaces only", lines.join(" ")],
    ["JSON", `{\n${lines.map((l) => l.replace(/^(.*?): (.*)$/, '  "$1": "$2"')).join(",\n")}\n}`],
    ["a bulleted list", lines.map((l) => l.replace(/^(.*?): (.*)$/, "- **$1**: `$2`")).join("\n")],
  ];
  it.each(shapes)("%s", (_, text) => {
    expect(readScheme(text)).toEqual({ scheme: { mode: "light", colours: COLOURS }, refused: [], faint: [] });
  });
});

describe("the box and the server read a text alike", () => {
  const cases = JSON.parse(readFileSync("../tests/fixtures/scheme_readings.json", "utf8")) as
    { name: string; text: string; reading: SchemeReading }[];
  it.each(cases.map(({ name, text, reading }) => [name, text, reading] as const))("%s", (_, text, reading) => {
    expect(readScheme(text)).toEqual(reading);
  });
});

describe("anything but a plain colour refuses the scheme and is named", () => {
  it.each([
    "url(https://evil.example/x)",
    "#fff url(https://evil.example/x)",
    "</style><script>alert(1)</script>",
    "expression(alert(1))",
    "var(--x)",
    "rgb(var(--x) 0 0)",
    "calc(1 + 1)",
    "color-mix(in oklab, #fff, #000)",
    "linear-gradient(#fff, #000)",
    "red",
    "inherit",
    "#ff",
    "#fffff",
    "rgb(1 2)",
    "rgb(300 0 0)",
    "rgb(1e999 0 0)",
    "oklch(63 0.1 140)",
    "oklch(none 0 0)",
    "javascript:alert(1)",
    "",
  ])("%s", (value) => {
    const { scheme, refused } = readScheme(withLine("surface", value));
    expect(scheme).toBeNull();
    expect(refused).toHaveLength(1);
    expect(refused[0]).toContain("surface");
  });

  it("a see-through colour", () => {
    for (const value of ["#ffffff80", "#fff8", "rgba(0, 0, 0, 0.5)", "oklch(0.5 0.1 20 / 50%)"]) {
      const { scheme, refused } = readScheme(withLine("border", value));
      expect(scheme).toBeNull();
      expect(refused[0]).toContain("see-through");
    }
    expect(readScheme(withLine("border", "rgba(0, 0, 0, 1)")).scheme?.colours.border).toBe("rgb(0 0 0)");
  });
});

it("a breakout after a colour leaves nothing but the colour", () => {
  const { scheme } = readScheme(withLine("surface", "#fafafa;} body{display:none} </style><img src=x onerror=alert(1)>"));
  expect(scheme).toEqual({ mode: "light", colours: COLOURS });
});

it("names off the table are left out", () => {
  const extra = "\nradius: 4px\nbackground-color: #f00\ncard-text: #f00\n--sidebar-width: 0\n__proto__: #f00\nconstructor: #f00";
  expect(readScheme(ANSWER + extra).scheme).toEqual({ mode: "light", colours: COLOURS });
});

it("a megabyte of text is refused, whatever is in it", () => {
  for (const text of [ANSWER + " ".repeat(1e6), "background:".repeat(1e5), "/*".repeat(5e5)]) {
    const { scheme, refused } = readScheme(text);
    expect(scheme).toBeNull();
    expect(refused).toHaveLength(1);
  }
});

it("what is missing is listed by name", () => {
  const text = ANSWER.split("\n").filter((l) => !/^(mode|working)/.test(l)).join("\n");
  expect(readScheme(text)).toMatchObject({ scheme: null, refused: ["Missing: `mode`, `working`."] });
  expect(readScheme("hello").refused).toHaveLength(1);
});

it("a sentence that mentions a mode after the scheme does not change it", () => {
  const said = `${ANSWER}\n\nA calm light mode: dark text on white.`;
  expect(readScheme(said).scheme?.mode).toBe("light");
  expect(readScheme(`${ANSWER}\nmode: dark`).scheme?.mode).toBe("dark");
});

it("text on the accent warns when it is faint", () => {
  expect(readScheme(withLine("on-primary", "#0055AB")).faint).toEqual([expect.stringContaining("on `primary`")]);
});

it("faint text warns and still gives the scheme", () => {
  // #767676 on white is 4.54:1 and #777777 is 4.48:1 (WebAIM's published examples).
  const onWhite = (quiet: string) =>
    withLine("text-quiet", quiet).replace(/^(surface|sidebar): .*$/gm, "$1: #ffffff");
  expect(readScheme(onWhite("#767676")).faint).toEqual([]);
  expect(readScheme(onWhite("#777777")).faint).toHaveLength(3);
  expect(readScheme(onWhite("#777777")).faint[0]).toContain("4.4:1");
  const { scheme, faint } = readScheme(withLine("text", "#767676"));
  expect(scheme).not.toBeNull();
  expect(faint).toHaveLength(3);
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

  it("refuses a colour of any length at once", () => {
    const began = performance.now();
    const long = `rgb(${"1".repeat(100_000)}x 0 0)`;
    expect(checkScheme({ mode: "light", colours: { ...COLOURS, text: long } })).toBeNull();
    expect(performance.now() - began).toBeLessThan(500);
  });

  it("loses names off the table", () => {
    expect(checkScheme({ ...stored, colours: { ...COLOURS, radius: "#fff" } })).toEqual(stored);
  });
});

describe("the prompt", () => {
  it("names every colour, and its example passes the check without a warning", () => {
    for (const name of COLOUR_NAMES) expect(SCHEME_PROMPT).toContain(`| ${name} |`);
    const example = /```\n([^]*?)```/.exec(SCHEME_PROMPT)![1];
    expect(readScheme(example)).toMatchObject({ refused: [], faint: [] });
  });

  it("tells an agent with a shell the command and the token's variable, and holds no token", () => {
    expect(SCHEME_PROMPT).toContain("yapit@latest set-scheme");
    expect(SCHEME_PROMPT).toContain("YAPIT_TOKEN");
    expect(SCHEME_PROMPT).not.toMatch(/yapit_|Bearer|@(?!latest)/);
  });

  it("shows Charcoal as index.css has it", () => {
    const css = readFileSync("src/index.css", "utf8");
    const charcoal = /\.dark:not\(\[class\*="theme-"\]\) \{([^}]*)\}/.exec(css)![1];
    expect(readScheme(`mode: dark\n${charcoal}`)).toEqual(readScheme(writeScheme(EXAMPLE_SCHEME)));
  });
});
