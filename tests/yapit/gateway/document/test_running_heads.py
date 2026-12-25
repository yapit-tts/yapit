"""Tests for telling running heads, running feet and page numbers from the text of a page."""

from collections.abc import Callable

import pytest

from yapit.gateway.document.running_heads import Line, Page, running_lines

BODY_SIZE = 10.0


def _page(*, head: list[str], foot: list[str], idx: int = 0, head_size: float = 9.0, landscape: bool = False) -> Page:
    """A page of ten lines of body text, no two alike, between a head row and a foot row."""
    width, height = (842.0, 595.0) if landscape else (595.0, 842.0)
    body = [Line(f"body text {idx * 10 + i} of the page, unlike any other", 150 + 20 * i, BODY_SIZE) for i in range(10)]
    return Page(
        [Line(text, 50, head_size) for text in head] + body + [Line(text, height - 30, 9.0) for text in foot],
        width,
        height,
    )


def _removed(pages: dict[int, Page]) -> dict[int, list[str]]:
    found = running_lines(pages)
    return {idx: [page.lines[position].text for position in sorted(found[idx])] for idx, page in pages.items()}


def _book(
    head: Callable[[int], list[str]], foot: Callable[[int], list[str]] = lambda idx: [], **page
) -> dict[int, Page]:
    return {idx: _page(head=head(idx), foot=foot(idx), idx=idx, **page) for idx in range(20)}


def test_a_title_and_page_number_on_facing_pages():
    def head(idx: int) -> list[str]:
        return ["Infinite Powers", "|", str(idx + 131)] if idx % 2 else [str(idx + 131), "The Vocabulary of Change"]

    pages = _book(head)
    assert _removed(pages) == {idx: head(idx) for idx in pages}


@pytest.mark.parametrize(
    "foot", [lambda i: [str(i + 1)], lambda i: [f"Seite {i + 1} von 20"], lambda i: [f"{i + 40} | A Book"]]
)
def test_a_page_number_in_the_foot(foot: Callable[[int], list[str]]):
    pages = _book(lambda idx: [], foot)
    assert _removed(pages) == {idx: foot(idx) for idx in pages}


def test_roman_page_numbers():
    numerals = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"]
    pages = {idx: _page(head=[], foot=[numeral], idx=idx) for idx, numeral in enumerate(numerals)}
    assert _removed(pages) == {idx: [numeral] for idx, numeral in enumerate(numerals)}


def test_a_notice_on_every_page_without_a_number():
    notice = "Published as a conference paper at ICLR 2026"
    pages = _book(lambda idx: [], lambda idx: [notice])
    assert _removed(pages) == {idx: [notice] for idx in pages}


def test_two_rows_in_the_foot():
    pages = _book(lambda idx: [], lambda idx: [str(idx + 1)])
    for idx, page in pages.items():
        pages[idx] = page._replace(lines=[*page.lines, Line("A Publisher, London", 825, 7.0)])
    assert _removed(pages) == {idx: [str(idx + 1), "A Publisher, London"] for idx in pages}


def test_a_number_that_is_not_the_pages_own_stays():
    """The first line of page 7 is a formula's 3."""
    pages = _book(lambda idx: ["3"] if idx == 7 else [str(idx + 100)])
    assert _removed(pages) == {idx: [] if idx == 7 else [str(idx + 100)] for idx in pages}


def test_a_label_whose_number_changes_stays():
    """A result per page: what differs is what the page says."""
    pages = _book(lambda idx: [f"Your score: {(idx * 37) % 100}"])
    assert not any(_removed(pages).values())


def test_a_label_that_counts_up_beside_a_page_number_stays():
    pages = _book(lambda idx: [f"Day {idx + 1}"], lambda idx: [str(idx + 15)])
    assert _removed(pages) == {idx: [str(idx + 15)] for idx in pages}


def test_a_page_count_beside_another_page_number_goes():
    pages = _book(lambda idx: [f"Page {idx + 1} of 20"], lambda idx: [str(idx + 1015)])
    assert _removed(pages) == {idx: [f"Page {idx + 1} of 20", str(idx + 1015)] for idx in pages}


@pytest.mark.parametrize("labels", [["(a)", "(b)", "107"], ["107", "a line of the text"]])
def test_text_beside_the_pages_own_number_stays(labels: list[str]):
    def head(idx: int) -> list[str]:
        return labels if idx == 7 else [str(idx + 100), "A Title"]

    pages = _book(head)
    assert _removed(pages) == {idx: [] if idx == 7 else head(idx) for idx in pages}


def test_a_page_number_alone_on_a_page_of_figures():
    pages = _book(lambda idx: [], lambda idx: [str(idx + 100)])
    pages[7] = pages[7]._replace(lines=pages[7].lines[-1:])
    assert _removed(pages)[7] == ["107"]


def test_a_caption_at_the_height_of_the_heads_stays():
    pages = _book(lambda idx: ["Table 9.1"] if 5 <= idx <= 9 else ["The Critical Point"])
    assert _removed(pages) == {idx: [] if 5 <= idx <= 9 else ["The Critical Point"] for idx in pages}


def test_text_that_starts_at_one_height_by_chance_stays():
    """A name over a chat bubble, first on five pages, where other pages start with other text."""
    pages = _book(lambda idx: ["Desdemona"] if 8 <= idx <= 12 else [f"another first line, number {idx * 7} of them"])
    assert not any(_removed(pages).values())


def test_a_heading_larger_than_the_text_stays():
    pages = _book(lambda idx: ["Arithmetic on Floating Point Numbers"], head_size=18.0)
    assert not any(_removed(pages).values())


def test_a_slide_title_that_runs_on_stays_and_the_footer_of_the_deck_goes():
    pages = _book(
        lambda idx: ["Distance and Centrality"] if idx < 9 else [f"Title {chr(97 + idx) * 5}"],
        lambda idx: ["Algorithms and Data Structures 2"],
        landscape=True,
    )
    assert set(map(tuple, _removed(pages).values())) == {("Algorithms and Data Structures 2",)}


def test_nothing_behind_a_line_of_body_text_is_removed():
    """A line that repeats on every page, below one that does not."""
    pages = _book(lambda idx: [f"an opening line {idx * 3} that differs"])
    for idx, page in pages.items():
        pages[idx] = page._replace(lines=[*page.lines, Line("the same words on every page", 70, 9.0)])
    assert not any(_removed(pages).values())


@pytest.mark.parametrize("count", [1, 4])
def test_a_document_of_a_few_pages_is_left_alone(count: int):
    pages = {idx: _page(head=["A Title"], foot=[str(idx + 1)], idx=idx) for idx in range(count)}
    assert not any(_removed(pages).values())
