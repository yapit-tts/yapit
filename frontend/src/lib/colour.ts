export interface Colour {
  /** Written out again from the parsed numbers, never the text that was read. */
  css: string;
  /** WCAG relative luminance, 0 to 1. */
  luminance: number;
}

type Triple = [number, number, number];

const HEX = /^#(?:[\da-f]{3,4}|[\da-f]{6}|[\da-f]{8})$/i;
const FUNCTION = /^(rgba?|hsla?|oklch)\(([^()]*)\)$/i;
const NUMBER = /^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(%|deg)?$/i;

/** NUMBER takes quadratic time on a long run of digits. */
const MAX_COLOUR_LENGTH = 200;

/** Reads hex, rgb(), hsl() or oklch() with plain numbers in it; null for anything else. */
export function readColour(text: string): Colour | "see-through" | null {
  if (text.length > MAX_COLOUR_LENGTH) return null;
  const trimmed = text.trim();
  if (HEX.test(trimmed)) return readHex(trimmed.slice(1).toLowerCase());

  const call = FUNCTION.exec(trimmed);
  if (!call) return null;
  const parts = call[2].trim().split(/\s*[,/]\s*|\s+/);
  if (parts.length !== 3 && parts.length !== 4) return null;
  if (parts.length === 4) {
    const alpha = readNumber(parts[3], { max: 1, percentOf: 1 });
    if (alpha === null) return null;
    if (alpha < 1) return "see-through";
  }

  switch (call[1].toLowerCase()) {
    case "rgb":
    case "rgba":
      return readRgb(parts);
    case "hsl":
    case "hsla":
      return readHsl(parts);
    default:
      return readOklch(parts);
  }
}

export function contrast(a: Colour, b: Colour): number {
  const [darker, lighter] = [a.luminance, b.luminance].sort((x, y) => x - y);
  return (lighter + 0.05) / (darker + 0.05);
}

function readHex(digits: string): Colour | "see-through" {
  const full = digits.length <= 4 ? [...digits].map((d) => d + d).join("") : digits;
  if (full.length === 8 && !full.endsWith("ff")) return "see-through";
  const channels = [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16) / 255) as Triple;
  return { css: `#${full.slice(0, 6)}`, luminance: luminance(channels.map(toLinear) as Triple) };
}

function readRgb(parts: string[]): Colour | null {
  const channels = parts.slice(0, 3).map((part) => readNumber(part, { max: 255, percentOf: 255 }));
  if (!allRead(channels)) return null;
  return {
    css: `rgb(${channels.join(" ")})`,
    luminance: luminance(channels.map((c) => toLinear(c / 255)) as Triple),
  };
}

function readHsl(parts: string[]): Colour | null {
  const read = [
    readHue(parts[0]),
    readNumber(parts[1], { max: 100, percentOf: 100 }),
    readNumber(parts[2], { max: 100, percentOf: 100 }),
  ];
  if (!allRead(read)) return null;
  const [h, s, l] = read;
  // https://www.w3.org/TR/css-color-4/#hsl-to-rgb
  const channel = (n: number) => {
    const k = (n + h / 30) % 12;
    return l / 100 - (s / 100) * Math.min(l / 100, 1 - l / 100) * Math.max(-1, Math.min(k - 3, 9 - k, 1));
  };
  return {
    css: `hsl(${h} ${s}% ${l}%)`,
    luminance: luminance([channel(0), channel(8), channel(4)].map(toLinear) as Triple),
  };
}

function readOklch(parts: string[]): Colour | null {
  const read = [
    readNumber(parts[0], { max: 1, percentOf: 1 }),
    readNumber(parts[1], { max: 0.5, percentOf: 0.4 }),
    readHue(parts[2]),
  ];
  if (!allRead(read)) return null;
  const [lightness, chroma, hue] = read;
  const a = chroma * Math.cos((hue * Math.PI) / 180);
  const b = chroma * Math.sin((hue * Math.PI) / 180);
  // https://bottosson.github.io/posts/oklab/
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return {
    css: `oklch(${read.join(" ")})`,
    luminance: luminance([
      4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
      -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
      -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
    ]),
  };
}

function readNumber(text: string, { max, percentOf }: { max: number; percentOf: number }): number | null {
  const match = NUMBER.exec(text);
  if (!match || match[2]?.toLowerCase() === "deg") return null;
  const value = match[2] ? (Number(match[1]) / 100) * percentOf : Number(match[1]);
  return value >= 0 && value <= max ? value : null;
}

function readHue(text: string): number | null {
  const match = NUMBER.exec(text);
  if (!match || match[2] === "%") return null;
  const hue = Number(match[1]);
  return Number.isFinite(hue) ? ((hue % 360) + 360) % 360 : null;
}

function allRead(values: (number | null)[]): values is Triple {
  return values.every((value) => value !== null);
}

function toLinear(channel: number): number {
  return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
}

function luminance(linear: Triple): number {
  const [r, g, b] = linear.map((channel) => Math.min(1, Math.max(0, channel)));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
