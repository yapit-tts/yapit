"""Reads a custom colour scheme out of text, as the settings box does in frontend/src/lib/scheme.ts and colour.ts.

tests/fixtures/scheme_readings.json holds the two to the same readings.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Literal

Mode = Literal["dark", "light"]

COLOUR_NAMES = (
    "background",
    "surface",
    "sidebar",
    "border",
    "text",
    "text-quiet",
    "primary",
    "on-primary",
    "highlight",
    "success",
    "warning",
    "error",
    "working",
)

_TEXT_BACKDROPS = ("background", "surface", "sidebar")
_TEXT_CONTRAST = {
    "text": (7, _TEXT_BACKDROPS),
    "text-quiet": (4.5, _TEXT_BACKDROPS),
    "on-primary": (4.5, ("primary",)),
}

MAX_TEXT_LENGTH = 10_000


@dataclass(frozen=True)
class Scheme:
    mode: Mode
    colours: dict[str, str]


@dataclass(frozen=True)
class SchemeReading:
    """`scheme` is None exactly when `refused` has something in it."""

    scheme: Scheme | None
    refused: list[str] = field(default_factory=list)
    faint: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Colour:
    css: str  # written out again from the parsed numbers, never the text that was read
    luminance: float  # WCAG relative luminance, 0 to 1


# What JavaScript's \s and trim() take. re.ASCII keeps every other class, and case folding, to the ones JavaScript has.
_SPACES = " \t\n\r\f\v\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_S = f"[{_SPACES}]"
_OUTER_SPACES = re.compile(f"^{_S}+|{_S}+\\Z")

_NAMES = "|".join(sorted(("mode", *COLOUR_NAMES), key=len, reverse=True))
_NEXT = rf"{_S}*(?:\Z|,|//|(?:--)?(?:{_NAMES}){_S}*:)"
_PAIR = re.compile(
    rf"(?<![\w-])(?:--)?({_NAMES}){_S}*:(?:(?!\n){_S})*(?=([^\n;{{}}]{{0,200}}))", re.IGNORECASE | re.ASCII
)
_COLOUR_VALUE = re.compile(rf"(#[\da-f]+|[a-z]+\([^()]*\)){_NEXT}", re.IGNORECASE | re.ASCII)
_MODE_VALUE = re.compile(rf"(dark|light){_NEXT}", re.IGNORECASE | re.ASCII)

_HEX = re.compile(r"#(?:[\da-f]{3,4}|[\da-f]{6}|[\da-f]{8})", re.IGNORECASE | re.ASCII)
_FUNCTION = re.compile(r"(rgba?|hsla?|oklch)\(([^()]*)\)", re.IGNORECASE | re.ASCII)
_NUMBER = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)(%|deg)?", re.IGNORECASE | re.ASCII)
_SEPARATOR = re.compile(rf"{_S}*[,/]{_S}*|{_S}+")


def read_scheme(text: str) -> SchemeReading:
    """Finds a scheme's `name: value` pairs wherever they stand in the text.

    As in CSS, the last readable value of a name counts.
    """
    if len(text) > MAX_TEXT_LENGTH:
        return SchemeReading(
            None, [f"This text is longer than {MAX_TEXT_LENGTH:,} characters. Answer with the scheme alone."]
        )

    plain = re.sub(r"[\"'`*]", " ", _without_comments(text))
    mode: Mode | None = None
    colours: dict[str, _Colour] = {}
    unread: dict[str, str] = {}

    for pair in _PAIR.finditer(plain):
        name = pair[1].lower()
        value = _trim(pair[2])
        if not value:
            continue
        if name == "mode":
            if read := _MODE_VALUE.match(value):
                mode = "dark" if read[1].lower() == "dark" else "light"
            else:
                unread[name] = f"`mode: {_shorten(value)}` has to be `mode: dark` or `mode: light`."
            continue
        found = _COLOUR_VALUE.match(value)
        colour = _read_colour(found[1]) if found else None
        if colour == "see-through":
            unread[name] = f"`{name}: {_shorten(value)}` is see-through. It has to be a solid colour, without alpha."
        elif colour is None:
            unread[name] = (
                f"`{name}: {_shorten(value)}` could not be read. "
                "A colour is hex, rgb(), hsl() or oklch() with plain numbers in it."
            )
        else:
            colours[name] = colour

    if mode is None and not colours and not unread:
        return SchemeReading(None, ["There is no scheme in this text. A scheme is lines like `background: #1a1a1a`."])

    lacking = [name for name in COLOUR_NAMES if name not in colours]
    if mode is None or lacking:
        if mode is None:
            lacking.insert(0, "mode")
        missing = ", ".join(f"`{name}`" for name in lacking if name not in unread)
        refused = [unread[name] for name in lacking if name in unread]
        return SchemeReading(None, refused + ([f"Missing: {missing}."] if missing else []))

    scheme = Scheme(mode, {name: colours[name].css for name in COLOUR_NAMES})
    return SchemeReading(scheme, faint=_find_faint(colours))


def _without_comments(text: str) -> str:
    # One pass: a /\*.*?\*/ search takes quadratic time on a run of unclosed "/*".
    kept = []
    end = 0
    while (start := text.find("/*", end)) >= 0 and (close := text.find("*/", start + 2)) >= 0:
        kept += [text[end:start], " "]
        end = close + 2
    return "".join([*kept, text[end:]])


def _find_faint(colours: dict[str, _Colour]) -> list[str]:
    faint = []
    for name, (least, backdrops) in _TEXT_CONTRAST.items():
        for backdrop in backdrops:
            ratio = _contrast(colours[name], colours[backdrop])
            if ratio < least:
                # Rounded down, so a miss never reads as the ratio it missed.
                shown = math.floor(ratio * 10) / 10
                faint.append(f"`{name}` is faint on `{backdrop}`: {shown:.1f}:1, where at least {least}:1 reads well.")
    return faint


def _contrast(a: _Colour, b: _Colour) -> float:
    darker, lighter = sorted((a.luminance, b.luminance))
    return (lighter + 0.05) / (darker + 0.05)


def _read_colour(text: str) -> _Colour | Literal["see-through"] | None:
    if _HEX.fullmatch(text):
        return _read_hex(text[1:].lower())

    call = _FUNCTION.fullmatch(text)
    if not call:
        return None
    parts = _SEPARATOR.split(_trim(call[2]))
    if len(parts) not in (3, 4):
        return None
    if len(parts) == 4:
        alpha = _read_number(parts[3], most=1, percent_of=1)
        if alpha is None:
            return None
        if alpha < 1:
            return "see-through"

    readers = {"rgb": _read_rgb, "rgba": _read_rgb, "hsl": _read_hsl, "hsla": _read_hsl, "oklch": _read_oklch}
    return readers[call[1].lower()](parts)


def _read_hex(digits: str) -> _Colour | Literal["see-through"]:
    full = "".join(d + d for d in digits) if len(digits) <= 4 else digits
    if len(full) == 8 and not full.endswith("ff"):
        return "see-through"
    r, g, b = (_to_linear(int(full[i : i + 2], 16) / 255) for i in (0, 2, 4))
    return _Colour(f"#{full[:6]}", _luminance(r, g, b))


def _read_rgb(parts: list[str]) -> _Colour | None:
    r, g, b = (_read_number(part, most=255, percent_of=255) for part in parts[:3])
    if r is None or g is None or b is None:
        return None
    return _Colour(
        f"rgb({_write(r)} {_write(g)} {_write(b)})",
        _luminance(_to_linear(r / 255), _to_linear(g / 255), _to_linear(b / 255)),
    )


def _read_hsl(parts: list[str]) -> _Colour | None:
    h = _read_hue(parts[0])
    s = _read_number(parts[1], most=100, percent_of=100)
    l = _read_number(parts[2], most=100, percent_of=100)
    if h is None or s is None or l is None:
        return None

    # https://www.w3.org/TR/css-color-4/#hsl-to-rgb
    def channel(n: int) -> float:
        k = (n + h / 30) % 12
        return l / 100 - (s / 100) * min(l / 100, 1 - l / 100) * max(-1, min(k - 3, 9 - k, 1))

    return _Colour(
        f"hsl({_write(h)} {_write(s)}% {_write(l)}%)",
        _luminance(_to_linear(channel(0)), _to_linear(channel(8)), _to_linear(channel(4))),
    )


def _read_oklch(parts: list[str]) -> _Colour | None:
    lightness = _read_number(parts[0], most=1, percent_of=1)
    chroma = _read_number(parts[1], most=0.5, percent_of=0.4)
    hue = _read_hue(parts[2])
    if lightness is None or chroma is None or hue is None:
        return None
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    # https://bottosson.github.io/posts/oklab/
    l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3
    return _Colour(
        f"oklch({_write(lightness)} {_write(chroma)} {_write(hue)})",
        _luminance(
            4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
            -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
            -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
        ),
    )


def _read_number(text: str, *, most: float, percent_of: float) -> float | None:
    found = _NUMBER.fullmatch(text)
    if not found or (found[2] or "").lower() == "deg":
        return None
    value = float(found[1]) / 100 * percent_of if found[2] else float(found[1])
    return value if 0 <= value <= most else None


def _read_hue(text: str) -> float | None:
    found = _NUMBER.fullmatch(text)
    if not found or found[2] == "%":
        return None
    hue = float(found[1])
    return (math.fmod(hue, 360) + 360) % 360 if math.isfinite(hue) else None


def _write(number: float) -> str:
    return repr(number + 0.0).removesuffix(".0")  # + 0.0 turns -0.0 into 0.0


def _to_linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _luminance(r: float, g: float, b: float) -> float:
    r, g, b = (min(1.0, max(0.0, channel)) for channel in (r, g, b))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _trim(text: str) -> str:
    return _OUTER_SPACES.sub("", text)


def _shorten(value: str) -> str:
    return f"{value[:40]}…" if len(value) > 40 else value
