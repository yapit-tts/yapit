"""Put words back together that a page printed in two halves, hyphenated at the end of a line."""

import re
from collections import Counter
from collections.abc import Iterable
from itertools import pairwise, zip_longest
from typing import NamedTuple

SOFT_HYPHEN = "\u00ad"

_WORD = re.compile(r"[^\W\d_]+(?:[-\u2010][^\W\d_]+)*")
_FIRST_HALF = re.compile(rf"(\S*?)([^\W\d_]{{2,}})([-\u2010]?{SOFT_HYPHEN}+[-\u2010]?|[-\u2010])\s*$")
_SECOND_HALF = re.compile(r"\s*([^\W\d_]+)(\S*)")
# "pre- and post-war": the hyphen stands for the rest of a compound that comes later.
_CONJUNCTIONS = frozenset(["and", "or", "nor", "to", "but", "und", "oder", "bis", "et", "ou", "y", "o", "e"])
# Fewer uses than this are no sign of a word: a page that starts in the middle of one leaves "ing" or "ment".
_USES_OF_A_WORD = 3


class _Split(NamedTuple):
    """A word over a line end: "(self-atten-" and "tion)," are "(self-", "atten", "-", "tion" and "),"."""

    lead: str
    first: str
    hyphens: str
    second: str
    trail: str

    @classmethod
    def between(cls, before: str, after: str) -> "_Split | None":
        first, second = _FIRST_HALF.search(before), _SECOND_HALF.match(after)
        return cls(*first.groups(), *second.groups()) if first and second else None


class Hyphenation:
    """What a document's own words say about its split words.

    A line-end hyphen either splits a word ("architec-/tures") or belongs to a compound
    ("well-/developed"), and the page prints both the same. The rest of the document usually
    writes the word out one way or the other. Where it does not, two halves that it uses as words
    of their own are a compound, and any other word follows what most split words turned out to be.
    """

    def __init__(self, paragraphs: Iterable[list[str]]) -> None:
        self._words: Counter[str] = Counter()
        splits: list[_Split] = []
        for lines in paragraphs:
            # The halves of a split word are no words of the document.
            is_second_half = False
            for line, following in zip_longest(lines, lines[1:], fillvalue=""):
                whole_words = _SECOND_HALF.sub(r"\2", line, count=1) if is_second_half else line
                split = _Split.between(line, following)
                if split is not None:
                    splits.append(split)
                    whole_words = _FIRST_HALF.sub(r"\1", whole_words)
                self._count(whole_words)
                is_second_half = split is not None
        votes = Counter(self._evidence(split) for split in splits)
        self._default = "" if votes[""] > votes["-"] else "-"

    def rejoin(self, before: str, after: str) -> str | None:
        """`before` with the second half of its last word put back, or None where no word is split.

        The second half is everything up to the first space of `after`.
        """
        split = _Split.between(before, after)
        if split is None or (joint := self._joint(split)) is None:
            return None
        return before.rstrip().removesuffix(split.hyphens) + joint + split.second + split.trail

    def _joint(self, split: _Split) -> str | None:
        """What stands between the halves: nothing, a hyphen, or None where they are two words."""
        if set(split.hyphens) == {SOFT_HYPHEN}:
            return ""
        if SOFT_HYPHEN in split.hyphens or not split.second[0].islower() or re.search(r"[/@_\d]", split.lead):
            return "-"
        evidence = self._evidence(split)
        if split.second in _CONJUNCTIONS and evidence != "":
            return "-" if split.trail.startswith("-") else None
        if evidence is not None:
            return evidence
        halves = (split.first, split.second)
        if all(len(half) > 2 and self._words[half.lower()] >= _USES_OF_A_WORD for half in halves):
            return "-"
        return self._default

    def _evidence(self, split: _Split) -> str | None:
        whole = self._words[f"{split.first}{split.second}".lower()]
        compound = self._words[f"{split.first}-{split.second}".lower()]
        if whole == compound == 0:
            return None
        return "" if whole >= compound else "-"

    def _count(self, line: str) -> None:
        for word in _WORD.findall(without_soft_hyphens(line).lower().replace("\u2010", "-")):
            parts = word.split("-")
            self._words.update(parts)
            self._words.update(f"{a}-{b}" for a, b in pairwise(parts))


def without_soft_hyphens(text: str) -> str:
    return re.sub(rf"-{SOFT_HYPHEN}+[-\u2010]?", "-", text).replace(SOFT_HYPHEN, "")


def runs_across(before: str, after: str) -> bool:
    """Whether a word is split between two paragraphs, which takes more than between two lines of one."""
    split = _Split.between(before, after)
    return split is not None and len(split.second) > 1 and split.second.islower()


def rejoin_lines(lines: list[str], hyphenation: Hyphenation) -> list[str]:
    """The lines of a paragraph, each split word whole on the line it starts on."""
    result: list[str] = []
    for line in lines:
        whole = hyphenation.rejoin(result[-1], line) if result else None
        if whole is None:
            result.append(line)
            continue
        result[-1] = whole
        rest = line.split(maxsplit=1)[1:]
        result += rest
    return result
