"""Tests for putting words back together that a line end split."""

import pytest

from yapit.gateway.document.hyphenation import SOFT_HYPHEN, Hyphenation, rejoin_lines


def _rejoined(split: list[str], rest: str = "") -> str:
    return "\n".join(rejoin_lines(split, Hyphenation([split, [rest]])))


MOSTLY_SPLIT_WORDS = "trans-\nformer lan-\nguage and a transformer language"


def _in_document_that_splits_words(split: list[str], rest: str = "") -> str:
    document = [MOSTLY_SPLIT_WORDS.split("\n"), split, [rest]]
    return "\n".join(rejoin_lines(split, Hyphenation(document)))


def test_a_word_written_out_elsewhere_loses_the_hyphen():
    assert (
        _rejoined(["the same architec-", "tures are used"], "Architectures differ.")
        == "the same architectures\nare used"
    )


def test_a_compound_written_elsewhere_keeps_it():
    assert (
        _in_document_that_splits_words(["a well-", "developed theory"], "It is well-developed.")
        == "a well-developed\ntheory"
    )


def test_the_commoner_spelling_decides():
    rest = "fine-tuning fine-tuning finetuning"
    assert _rejoined(["during fine-", "tuning."], rest) == "during fine-tuning."


def test_an_unknown_word_follows_the_other_split_words_of_the_document():
    assert _in_document_that_splits_words(["the improb-", "ability drive"]) == "the improbability\ndrive"


def test_two_words_of_their_own_are_a_compound():
    rest = "representation and learning, " * 3
    split = ["and representation-", "learning models"]
    assert _in_document_that_splits_words(split, rest) == "and representation-learning\nmodels"


def test_the_halves_of_a_split_word_are_no_evidence_for_themselves():
    assert _in_document_that_splits_words(["one coun-", "ter and one coun-", "ter"]) == "one counter\nand one counter"


def test_without_any_evidence_the_hyphen_stays():
    assert _rejoined(["the improb-", "ability drive"]) == "the improb-ability\ndrive"


@pytest.mark.parametrize("second", ["and post-war years", "or post-war years", "und Nachkriegszeit"])
def test_a_hanging_hyphen_is_left_alone(second: str):
    assert _in_document_that_splits_words(["the pre-", second]) == f"the pre-\n{second}"


def test_a_word_that_ends_in_a_conjunction():
    assert _rejoined(["a mi-", "nor change"], "A minor one.") == "a minor\nchange"


def test_a_compound_split_before_its_conjunction():
    assert _in_document_that_splits_words(["read left-", "to-right order"]) == "read left-to-right\norder"


def test_a_hyphen_with_a_soft_hyphen_beside_it_is_printed_by_the_author():
    assert _in_document_that_splits_words([f"it is goal-{SOFT_HYPHEN}", "directed"]) == "it is goal-directed"


def test_a_soft_hyphen_always_splits_a_word():
    assert _rejoined([f"the improb{SOFT_HYPHEN}", "ability drive"]) == "the improbability\ndrive"


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["by Smith-", "Jones et al."], "by Smith-Jones\net al."),
        (["see https://example.org/a-", "page for more"], "see https://example.org/a-\npage for more"),
        (["see https://example.org/some-", "page for more"], "see https://example.org/some-page\nfor more"),
    ],
)
def test_names_and_addresses_keep_their_hyphen(lines: list[str], expected: str):
    assert _in_document_that_splits_words(lines) == expected


@pytest.mark.parametrize("line", ["a dash -", "a range 3-", "x -", "the idea--", "the idea---", ""])
def test_a_line_that_ends_in_no_word_is_left_alone(line: str):
    assert _in_document_that_splits_words([line, "more text"]) == f"{line}\nmore text"


def test_a_word_over_three_lines():
    assert (
        _in_document_that_splits_words(["inter-", "nation-", "alization"], "internationalization")
        == "internationalization"
    )
