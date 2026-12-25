"""Tests for joining extracted pages into one document."""

import pytest

from yapit.gateway.document.orchestration import process_pages_to_document, stitch_pages
from yapit.gateway.document.types import ExtractedPage
from yapit.gateway.markdown.models import StructuredDocument
from yapit.gateway.markdown.transformer import DocumentTransformer


def test_a_sentence_over_a_page_break_is_spoken_whole():
    pages = {
        4: ExtractedPage(markdown="The march asked them to", images=[]),
        5: ExtractedPage(markdown="unpack their privilege.\n\nNext paragraph.", images=[]),
    }
    processed = process_pages_to_document(pages, DocumentTransformer(max_block_chars=250))
    document = StructuredDocument.model_validate_json(processed.structured_content)
    assert document.get_audio_blocks() == ["The march asked them to unpack their privilege.", "Next paragraph."]


def test_a_closing_bracket_does_not_end_a_sentence():
    assert stitch_pages({0: "the hidden size (768)", 1: "is fixed."}) == "the hidden size (768) is fixed."


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("as shown by Gilpin", "<yap-show>et al. (2021)</yap-show> in a later paper."),
        ("as in earlier work <yap-show>[12]</yap-show>", "and in ours."),
    ],
)
def test_a_silent_citation_at_the_break_does_not_split_the_sentence(before: str, after: str):
    assert stitch_pages({0: before, 1: after}) == f"{before} {after}"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("The chapter ends here.", "iPhones open the next one."),
        ('And then she said "stop."', "and so on."),
        ("It ends in *emphasis.*", "and so on."),
        ("no full stop here", "A capital starts a paragraph that ends in a full stop."),
        ("Text.\n\n## A heading of many words", "lowercase text goes on."),
        ("| a | b |\n|---|---|\n| 1 | 2 |", "lowercase text goes on."),
        ("[^1]: A footnote without a stop", "lowercase text goes on."),
        ("- a list item", "lowercase text goes on."),
        ("```\none two three four\n```", "lowercase text goes on."),
        ("$$\nx + y = z\n$$", "where x is a number."),
        ("![](figure.png)<yap-cap>Figure 1 shows the whole</yap-cap>", "lowercase text goes on."),
        ("The sentence stops at the foot\n\nThe Infinite Powers Book\n142", "sections and restful flat sections."),
        ("The sentence stops at a figure\n\n2 slices", "what is interesting to observe is this."),
        ("The population is made of", "genetic algorithms\n\nreplaced by the next one."),
    ],
)
def test_anything_else_starts_a_new_paragraph(before: str, after: str):
    assert stitch_pages({0: before, 1: after}) == f"{before}\n\n{after}"


def test_pages_the_reader_did_not_pick_consecutively_are_not_joined():
    assert (
        stitch_pages({2: "this page ends in the", 6: "middle of another."})
        == "this page ends in the\n\nmiddle of another."
    )


def test_blank_pages_leave_no_trace():
    assert stitch_pages({0: "One.", 1: " \n", 2: "Two."}) == "One.\n\nTwo."


def test_a_word_split_by_the_page_break_is_put_back_together():
    pages = {0: "The architectures differ.\n\nBut the same architec-", 1: "tures are used."}
    assert stitch_pages(pages) == "The architectures differ.\n\nBut the same architectures are used."
