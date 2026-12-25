"""Find the lines a document prints on every page: running heads, running feet and page numbers."""

import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping
from itertools import chain, pairwise
from typing import NamedTuple

NEIGHBOURS = 10  # pages before and after that say what a page here usually prints
_MARGIN = 0.15  # of the page height, at the top and at the bottom
_SAME_HEIGHT = 4.0  # pt
_MAX_DEPTH = 3  # rows of running lines on one edge
_KEPT_UP = 5  # pages of the thirteen around that count on with the page
_LARGER = 1.15  # times the size of body text, from which a line is a heading of the page's own

_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
_INTEGER = re.compile(r"(?<![\d.,])\d{1,4}(?![\d]|[.,]\d)")
_SAYS_PAGE = re.compile(r"\b(page|seite|p[aá]gina)\b|\d\s*(of|von|de|sur|/)\s*\d", re.IGNORECASE)
_AROUND_A_PAGE_NUMBER = re.compile(r"\W*(pp?|s)?\W*#\W*((of|von|de|sur)?\W*\d+)?\W*", re.IGNORECASE)
# What a page numbers besides itself.
_LABEL = re.compile(
    r"\W*(fig|tab|abb|box|algorithm|listing|exercise|theorem|example|question|problem|task|step|day|week|lesson"
    r"|beispiel|übung|aufgabe|frage|tag|woche|lektion)\w*\.?\s*\d",
    re.IGNORECASE,
)


class Line(NamedTuple):
    text: str
    left: float
    bottom: float
    size: float


class Page(NamedTuple):
    blocks: list[list[Line]]
    width: float
    height: float


Position = tuple[int, int]
"""A line's block on the page, and its place in the block."""


class _Numbering(NamedTuple):
    """One run of page numbers: the printed number less the page's index is the same on all its pages."""

    is_roman: bool
    offset: int


class _Numberings(NamedTuple):
    """The numberings a page is part of."""

    all: frozenset[_Numbering]
    alone: frozenset[_Numbering]
    """Those printed as a number with nothing beside it."""

    def of(self, text: str) -> frozenset[_Numbering]:
        """The numberings a number inside `text` can belong to.

        "Day 3" on the third page counts days where the page prints its own number too.
        """
        return self.all if not self.alone or _SAYS_PAGE.search(text) else self.alone


class _Row(NamedTuple):
    """The lines printed at one height: a page number at the left, a title at the right."""

    positions: list[Position]
    lines: list[Line]

    @property
    def bottom(self) -> float:
        return self.lines[-1].bottom


class _Text(NamedTuple):
    pattern: str
    """The text without the page's own number, which is what repeats from page to page."""
    is_blank: bool
    """No letter or digit: a bar or a dot between a title and its number."""
    is_page_number: bool
    may_repeat: bool
    """Whether to take the text for a running line where other pages print it too."""


class _EdgeRow(NamedTuple):
    bottom: float
    texts: list[_Text]
    has_page_number: bool
    is_number_alone: bool
    """Nothing but the page's number, in a numbering whose pages print it with nothing beside it."""

    @property
    def others(self) -> list[_Text]:
        return [text for text in self.texts if not (text.is_blank or text.is_page_number)]


def running_lines(pages: Mapping[int, Page]) -> dict[int, set[Position]]:
    """Where each page, by index, prints a running line.

    A row of text counts only where the pages around it vouch for it: each of its texts is the page's
    own number, or stands at the same height on pages nearby. Rows are taken from the edge inwards, so
    nothing behind a line of body text is reached. In doubt a line is body text.
    """
    rows = {idx: _rows(page) for idx, page in pages.items()}
    numberings = _numberings(rows)
    heading_size = _LARGER * _body_size(pages.values())
    found: dict[int, set[Position]] = {idx: set() for idx in pages}
    for from_top in (True, False):
        candidates = {idx: page_rows if from_top else page_rows[::-1] for idx, page_rows in rows.items()}
        for depth in range(_MAX_DEPTH):
            at_edge = {
                idx: _edge_row(idx, page_rows[depth], numberings[idx], heading_size)
                for idx, page_rows in candidates.items()
                if len(page_rows) > depth
            }
            printed_on = _pages_by_pattern(at_edge)
            running = [
                idx
                for idx, row in at_edge.items()
                if _in_margin(row, pages[idx], from_top) and _is_running(idx, at_edge, pages, printed_on)
            ]
            running = _without_first_table_header(running, at_edge)
            for idx in running:
                found[idx].update(candidates[idx][depth].positions)
            candidates = {idx: candidates[idx] for idx in running}
    return found


def _in_margin(row: _EdgeRow, page: Page, from_top: bool) -> bool:
    return row.bottom < _MARGIN * page.height if from_top else row.bottom > (1 - _MARGIN) * page.height


def _is_running(
    idx: int, at_edge: Mapping[int, _EdgeRow], pages: Mapping[int, Page], printed_on: Mapping[str, list[float]]
) -> bool:
    row = at_edge[idx]
    if all(text.is_blank for text in row.texts) or not all(text.may_repeat for text in row.others):
        return False
    if row.is_number_alone:
        # Where a chapter opens, the page number often moves from the head to the foot.
        return True

    window = [j for j in range(idx - NEIGHBOURS, idx + NEIGHBOURS + 1) if j != idx and j in pages and pages[j].blocks]
    near = {j: at_edge[j] for j in window if j in at_edge and abs(at_edge[j].bottom - row.bottom) < _SAME_HEIGHT}
    if 2 * len(near) < len(window):
        return False
    if not row.has_page_number:
        # Body text can start at the height of a running head: then most rows there are different.
        patterns = Counter(tuple(text.pattern for text in other.texts) for other in near.values())
        if sum(count for count in patterns.values() if count > 1) < 0.6 * len(near):
            return False

    if pages[idx].width > pages[idx].height:
        # The title of a slide repeats on the slides that go on with it; a deck's footer is on them all.
        return all(2 * _count_near(printed_on[text.pattern], row.bottom) >= len(pages) for text in row.others)
    needed = 1 if row.has_page_number else 4
    return all(_repeats(idx, text, near, needed) for text in row.others)


def _repeats(idx: int, text: _Text, near: Mapping[int, _EdgeRow], needed: int) -> bool:
    distances = [abs(j - idx) for j, other in near.items() if any(t.pattern == text.pattern for t in other.texts)]
    # Left and right pages often carry different heads, so the next one like it is two pages away.
    return len(distances) >= needed and min(distances) <= 2


def _pages_by_pattern(at_edge: Mapping[int, _EdgeRow]) -> dict[str, list[float]]:
    """The heights each text is printed at, one for each page that has it, in order."""
    heights: dict[str, list[float]] = {}
    for row in at_edge.values():
        for pattern in {text.pattern for text in row.texts}:
            heights.setdefault(pattern, []).append(row.bottom)
    return {pattern: sorted(bottoms) for pattern, bottoms in heights.items()}


def _count_near(heights: list[float], bottom: float) -> int:
    return bisect_left(heights, bottom + _SAME_HEIGHT) - bisect_right(heights, bottom - _SAME_HEIGHT)


def _without_first_table_header(running: list[int], at_edge: Mapping[int, _EdgeRow]) -> list[int]:
    """The header of a table that runs over many pages looks like a running head; its first one names the columns."""
    kept, seen = [], set()
    for idx in sorted(running):
        row = at_edge[idx]
        header = tuple(text.pattern for text in row.others)
        if len(header) >= 3 and not row.has_page_number and header not in seen:
            seen.add(header)
        else:
            kept.append(idx)
    return kept


def _edge_row(idx: int, row: _Row, own: _Numberings, heading_size: float) -> _EdgeRow:
    texts, has_page_number, is_number_alone = [], False, True
    for line in row.lines:
        text = " ".join(line.text.split())
        number = _bare_number(text)
        numbering = number and _Numbering(number[0], number[1] - idx)
        pattern = _without_own_number(idx, text.lower(), own.of(text))
        has_page_number |= numbering in own.all or pattern != text.lower()
        is_number_alone &= numbering in own.alone or re.search(r"\w", text) is None
        is_alone = pattern != text.lower() and _AROUND_A_PAGE_NUMBER.fullmatch(pattern) is not None
        texts.append(
            _Text(
                pattern=pattern,
                is_blank=re.search(r"\w", text) is None,
                is_page_number=numbering in own.all or is_alone,
                may_repeat=len(re.findall(r"[^\W\d_]", text)) >= 3
                and line.size <= heading_size
                and _LABEL.match(text) is None,
            )
        )
    return _EdgeRow(row.bottom, texts, has_page_number, has_page_number and is_number_alone)


def _without_own_number(idx: int, text: str, own: frozenset[_Numbering]) -> str:
    """`text` with the page's number replaced, once: the last page is "20 of 20" where the others are "# of 20"."""
    for match in _INTEGER.finditer(text):
        if _Numbering(False, int(match[0]) - idx) in own:
            return f"{text[: match.start()]}#{text[match.end() :]}"
    return text


def _numberings(rows: Mapping[int, list[_Row]]) -> dict[int, _Numberings]:
    printed, alone = {}, {}
    for idx, page_rows in rows.items():
        texts = [line.text for row in page_rows[:2] + page_rows[-2:] for line in row.lines]
        numbers = {number for text in texts if (number := _bare_number(text)) is not None}
        alone[idx] = {_Numbering(is_roman, number - idx) for is_roman, number in numbers}
        printed[idx] = alone[idx] | {_Numbering(False, int(n) - idx) for text in texts for n in _INTEGER.findall(text)}
    all_kept_up, alone_kept_up = _kept_up(printed), _kept_up(alone)
    return {idx: _Numberings(all_kept_up[idx], alone_kept_up[idx]) for idx in rows}


def _kept_up(printed: Mapping[int, set[_Numbering]]) -> dict[int, frozenset[_Numbering]]:
    """The numberings that the pages around each page keep up."""
    pages_of: dict[_Numbering, list[int]] = {}
    for idx in sorted(printed):
        for numbering in printed[idx]:
            pages_of.setdefault(numbering, []).append(idx)
    return {
        idx: frozenset(
            n for n in own if bisect_right(pages_of[n], idx + 6) - bisect_left(pages_of[n], idx - 6) >= _KEPT_UP
        )
        for idx, own in printed.items()
    }


def _bare_number(text: str) -> tuple[bool, int] | None:
    """The number that is all of the text, and whether it is roman."""
    bare = text.strip(" |·•-–—[]().").lower()
    if re.fullmatch(r"\d{1,4}", bare):
        return False, int(bare)
    if re.fullmatch(r"[ivxlcdm]{1,8}", bare):
        values = [_ROMAN[letter] for letter in bare]
        return True, sum(-a if a < b else a for a, b in pairwise([*values, 0]))
    return None


def _body_size(pages: Iterable[Page]) -> float:
    """The median type size of the document's characters."""
    characters: Counter[float] = Counter()
    for page in pages:
        for line in chain.from_iterable(page.blocks):
            characters[round(line.size, 1)] += len(line.text)
    half, seen = sum(characters.values()) / 2, 0
    for size in sorted(characters):
        seen += characters[size]
        if seen >= half:
            return size
    return 0.0


def _rows(page: Page) -> list[_Row]:
    placed = [
        ((b, i), line) for b, lines in enumerate(page.blocks) for i, line in enumerate(lines) if line.text.strip()
    ]
    rows: list[_Row] = []
    for position, line in sorted(placed, key=lambda item: item[1].bottom):
        if rows and abs(rows[-1].bottom - line.bottom) < _SAME_HEIGHT:
            rows[-1].positions.append(position)
            rows[-1].lines.append(line)
        else:
            rows.append(_Row([position], [line]))
    return rows
