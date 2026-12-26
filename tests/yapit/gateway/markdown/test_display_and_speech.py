"""What each construct shows and what it says, down to the malformed ones, and where long text is cut."""

import random

import pytest

from yapit.gateway.document.orchestration import process_pages_to_document
from yapit.gateway.document.types import ExtractedPage
from yapit.gateway.markdown import DocumentTransformer
from yapit.gateway.markdown.models import AudioChunk, FootnoteItem, FootnotesBlock, StructuredDocument
from yapit.gateway.markdown.transformer import TextSplitter

from .conftest import ast_contains, ast_text
from .test_ast_chunks import transform


def spoken(md: str, **limits) -> list[str]:
    return transform(md, **limits).get_audio_blocks()


def types(md: str) -> list[str]:
    return [block.type for block in transform(md).blocks]


@pytest.mark.parametrize(
    ("md", "said"),
    [
        ("Run `make test` now.", "Run make test now."),
        ("See x[^1].\n\n[^1]: y", "See x."),
        ("A <b>bold</b> word", "A bold word"),
        ("One<yap-cap>two</yap-cap> three", "One three"),
        ("One<yap-cap>two <yap-cap>x</yap-cap> y</yap-cap> three", "One y three"),
        ("One<yap-cap>two three", "One"),
        ("One</yap-cap></yap-speak></yap-show> two", "One two"),
        ("One <yap-show><yap-show>a</yap-show><yap-speak>b</yap-speak> c</yap-show>two", "One two"),
    ],
)
def test_what_a_paragraph_says(md, said):
    assert spoken(md)[0] == said


@pytest.mark.parametrize(
    ("md", "shown"),
    [
        ("*a <b>b</b>* **c** ~~d~~", "a b c d"),
        ("One<yap-cap>two <yap-cap>x</yap-cap> y</yap-cap> three", "One three"),
        ("One <yap-speak>two <yap-speak>x</yap-speak> *y*</yap-speak>three", "One three"),
        ("One <yap-show></yap-show><yap-speak></yap-speak>two", "One two"),
    ],
)
def test_what_a_paragraph_shows(md, shown):
    [block] = transform(md).blocks
    assert ast_text(block.ast).split() == shown.split()


@pytest.mark.parametrize("wrap", ["**{}**", "*{}*", "~~{}~~", "[{}](https://a.b)", "`{}`", "<yap-speak>{}</yap-speak>"])
def test_formatted_text_cut_in_two_keeps_its_format_in_both(wrap):
    words = " ".join(f"word{i}" for i in range(20))

    [block] = transform("Start " + wrap.format(words), max_block_chars=80).blocks

    said = " ".join(chunk.text for chunk in block.audio_chunks)
    assert said == f"Start {words}"
    kinds = [chunk.ast[-1].type for chunk in block.audio_chunks]
    assert len(kinds) > 1
    assert len(set(kinds)) == 1 and kinds[0] != "text"


def test_a_list_cut_from_its_sentence_stays_whole():
    long = "word " * 30
    [block] = transform(f"- {long}\n  - {long}\n  - b", max_block_chars=60).blocks

    lists = [node for chunk in block.items[0].audio_chunks for node in chunk.ast if node.type == "list"]
    assert len(lists) == 1
    assert len(lists[0].items) == 2


# Images and their captions


@pytest.mark.parametrize(
    ("md", "said"),
    [
        ("![A cat](c.png)", ["A cat"]),
        ("![A cat](c.png)<yap-speak>x</yap-speak>", ["A cat"]),
        ("![A cat](c.png)<yap-cap>unclosed", ["A cat"]),
        ("![A cat](c.png)<yap-cap>On a *mat*</yap-cap>", ["On a mat"]),
        ("![](c.png)", []),
    ],
)
def test_what_a_picture_says(md, said):
    [image] = transform(md).blocks
    assert image.type == "image"
    assert [chunk.text for chunk in image.audio_chunks] == said


@pytest.mark.parametrize(("query", "width"), [("?w=40", 40), ("?w=wide", None), ("", None)])
def test_a_pictures_width_comes_from_its_url(query, width):
    [image] = transform(f"![A cat](c.png{query})").blocks
    assert (image.src, image.width_pct) == ("c.png", width)


# Math and what it says

MATH = "$$\nx = 1\n$$\n\n"


@pytest.mark.parametrize(
    ("after", "said", "kinds"),
    [
        ("<yap-speak>x is one</yap-speak>", ["x is one"], ["math"]),
        ("<yap-speak>x *really* is one</yap-speak> ", ["x  is one"], ["math"]),
        ("<yap-speak>x is one</yap-speak> or so", [], ["math", "paragraph"]),
        ("<yap-speak>x is one", [], ["math", "paragraph"]),
        ("Text", [], ["math", "paragraph"]),
        ("# Next", [], ["math", "heading"]),
        ("\u00a0", [], ["math", "paragraph"]),
    ],
)
def test_an_equation_says_the_annotation_right_after_it(after, said, kinds):
    doc = transform(MATH + after)
    assert [block.type for block in doc.blocks] == kinds
    assert [chunk.text for chunk in doc.blocks[0].audio_chunks] == said


# yap-show over several blocks: shown, never said


@pytest.mark.parametrize(
    ("md", "kinds", "said"),
    [
        ("<yap-show>\nA\n\n- b\n\nC\n\n</yap-show>\n\nD", ["paragraph", "list", "paragraph", "paragraph"], ["D"]),
        ("<yap-show>\n\nA\n\n<div>B\n</yap-show>\n\nC", ["paragraph", "paragraph"], ["C"]),
        ("<yap-show>\n\n<div>\nB\n</div>\n\nA\n\n</yap-show>C", ["paragraph", "paragraph"], []),
        ("<yap-show>\n\nA\n\nB</yap-show>\n\nC", ["paragraph", "paragraph", "paragraph"], ["C"]),
        ("<yap-show>\n\nA", ["paragraph"], []),
        ("<yap-show>\n</yap-show>\n\nA", ["paragraph"], ["A"]),
        ("<yap-speak>\nA\n</yap-speak>\n\nB", ["paragraph"], ["B"]),
        ("<div>\nA\n</div>\n\nB", ["paragraph"], ["B"]),
        ("<yap-show>\n> A\n</yap-show>\n\nB", ["blockquote", "paragraph"], ["B"]),
    ],
)
def test_blocks_only_shown(md, kinds, said):
    doc = transform(md)
    assert [block.type for block in doc.blocks] == kinds
    assert doc.get_audio_blocks() == said


def test_two_notes_of_one_name_are_told_apart():
    doc = transform("<yap-show>\n# A[^1]\n[^1]: shown only\n</yap-show>\n\nB[^1]\n\n[^1]: said")

    notes = [item for block in doc.blocks if block.type == "footnotes" for item in block.items]
    assert [(note.label, note.has_ref, ast_text(note.blocks[0].ast)) for note in notes] == [
        ("1", True, "shown only"),
        ("1-2", True, "said"),
    ]
    refs = [block.ast[-1].label for block in doc.blocks if block.type in ("heading", "paragraph")]
    assert refs == ["1", "1-2"]
    assert doc.get_audio_blocks() == ["B", "said"]


def test_a_note_may_end_in_code():
    doc = transform("A[^1]\n\n[^1]: note\n\n    ```\n    code\n    ```")

    [note] = doc.blocks[-1].items
    assert [block.type for block in note.blocks] == ["paragraph", "code"]


# Quotes and callouts


@pytest.mark.parametrize("md", [">", "> - a", "> **[!NOTE]** a", "> \u00a0", "> [NOTE] a"])
def test_a_quote_that_is_no_callout(md):
    [quote] = transform(md).blocks
    assert (quote.type, quote.callout_type) == ("blockquote", None)


def test_a_callout_says_its_title_then_its_text():
    [callout] = transform("> [!TIP] Use `make` *or* <b>\n> $x$\n>\n> Second.").blocks

    assert callout.callout_type == "TEAL"
    assert callout.callout_title.split() == ["Use", "make", "or"]
    assert [block.type for block in callout.blocks] == ["paragraph", "paragraph"]
    assert ast_contains(callout.blocks[0].ast, "math_inline")
    assert callout.blocks[0].audio_chunks == []


def test_a_callout_of_a_marker_only_is_empty():
    [callout] = transform("> [!NOTE]").blocks
    assert (callout.callout_title, callout.blocks, callout.audio_chunks) == (None, [], [])


# Lists


def test_a_list_inside_a_list_item_without_text():
    [outer] = transform("- - a\n  - - b\n-").blocks

    assert [chunk.text for chunk in outer.items[0].audio_chunks] == ["a b"]
    assert (outer.items[1].ast, outer.items[1].audio_chunks) == ([], [])


@pytest.mark.parametrize("item", ["- {}\n\n  ```\n  code\n  ```", "- - {}\n\n    ```\n    code\n    ```"])
def test_code_in_a_list_item_leaves_its_text_said(item):
    assert spoken(item.format("Run this.")) == ["Run this."]


def test_a_list_after_code_in_a_list_item():
    [outer] = transform("- ```\n  code\n  ```\n  - a").blocks
    assert ast_text(outer.items[0].ast) == "a"


def test_each_paragraph_and_list_in_a_list_item_is_said_in_order():
    assert spoken("- $x$\n  - a\n\n    b\n  - c") == ["a b c"]


@pytest.mark.parametrize(
    ("paragraphs", "shown"),
    [
        (["$x$", "Said."], [("$x$", "Said.", "")]),
        (["One.", "$x$", "$y$", "Two.", "$z$"], [("", "One.", ""), ("$x$ $y$", "Two.", "$z$")]),
        (["$x$", "Some words. More words.", "$y$"], [("$x$", "Some words.", ""), ("", "More words.", "$y$")]),
    ],
)
def test_a_silent_paragraph_beside_a_list_stays_with_its_spoken_neighbour(paragraphs, shown):
    md = "- " + "\n\n  ".join(paragraphs) + "\n  - inner"
    [block] = transform(md, max_block_chars=12, min_chunk_size=2).blocks

    def text(nodes) -> str:
        return " ".join("".join(f"${n.content}$" if n.type == "math_inline" else n.content for n in nodes).split())

    *chunks, inner = block.items[0].audio_chunks
    assert [(text(c.silent_before), text(c.ast), text(c.silent_after)) for c in chunks] == shown
    assert text(n for c in chunks for n in [*c.silent_before, *c.ast, *c.silent_after]) == " ".join(paragraphs)
    assert [c.text for c in chunks] == [said for _, said, _ in shown]
    assert (inner.text, inner.silent_before, inner.silent_after) == ("inner", [], [])


def test_a_silent_list_under_spoken_text_is_not_shown_beside_it_too():
    [block] = transform("- Said.\n  - $x$").blocks

    [chunk] = block.items[0].audio_chunks
    assert (chunk.text, chunk.silent_before, chunk.silent_after) == ("Said.", [], [])
    assert [node.type for node in block.items[0].ast] == ["text", "text", "list"]


def test_a_heading_without_text_says_nothing():
    [heading] = transform("#").blocks
    assert (heading.type, heading.audio_chunks) == ("heading", [])


def test_the_audio_a_stored_note_carries_itself_is_in_its_place():
    note = FootnoteItem(label="1", blocks=[], audio_chunks=[AudioChunk(text="note", audio_block_idx=1, ast=[])])
    before = transform("Text").blocks
    doc = StructuredDocument(blocks=[FootnotesBlock(id="n", items=[note]), *before])

    assert doc.get_audio_blocks() == ["Text", "note"]


# Where long text is cut


def test_long_text_is_cut_into_all_of_its_words_and_no_chunk_far_over_the_limit():
    rng = random.Random(0)
    ends = [" ", " ", " ", ", ", "; ", ". ", "! ", ' said: "', ") "]
    for _ in range(500):
        limit, smallest = rng.randint(20, 80), rng.randint(1, 15)
        splitter = TextSplitter(limit, soft_limit_mult=1.2, min_chunk_size=smallest)
        text = "".join("x" * rng.randint(1, 30) + rng.choice(ends) for _ in range(rng.randint(1, 40))).strip()

        ranges = splitter.get_chunk_ranges(text)

        assert "".join(text[a:b] for a, b in ranges).split() == text.split()
        assert [a for a, _ in ranges[1:]] == [b for _, b in ranges[:-1]]
        # A sentence is left whole up to the soft limit, a cut one takes in a remainder too small to stand alone
        assert max(len(text[a:b].strip()) for a, b in ranges) <= max(splitter.soft_max, limit + smallest)


@pytest.mark.parametrize(
    ("text", "chunks"),
    [
        ("aaaa bbbb, cccc dddd eeee ffff", ["aaaa bbbb, ", "cccc dddd eeee ffff"]),
        ("aaaa bbbb cccc dddd eeee, ffff", ["aaaa bbbb cccc dddd ", "eeee, ffff"]),
        ("aaaa bbbb cccc dd, eeee", ["aaaa bbbb cccc dd, ", "eeee"]),
        ("a" * 45, ["a" * 20, "a" * 20, "a" * 5]),
        ("aaaa bbbb cccc ddddddddddd", ["aaaa bbbb cccc ", "ddddddddddd"]),
        ("aaaaaaaaaa bbbbbbb cccccc", ["aaaaaaaaaa bbbbbbb cccccc"]),
    ],
    ids=["at a pause", "pause out of reach", "small rest after the only pause", "one word", "words", "small rest"],
)
def test_a_sentence_over_the_limit(text, chunks):
    splitter = TextSplitter(20, soft_limit_mult=1.0, min_chunk_size=8)
    assert [text[a:b] for a, b in splitter.get_chunk_ranges(text)] == chunks


def test_nothing_is_cut_from_nothing():
    assert TextSplitter(20).get_chunk_ranges("") == []


def test_a_document_with_a_block_over_the_limit_is_still_made():
    transformer = DocumentTransformer(max_block_chars=50, soft_limit_mult=1.2, min_chunk_size=10)
    title = "word " * 30

    made = process_pages_to_document({0: ExtractedPage(markdown=f"> [!NOTE] {title}", images=[])}, transformer)

    assert StructuredDocument.model_validate_json(made.structured_content).get_audio_blocks() == [title.strip()]


def test_an_annotation_that_starts_with_spaces_is_cut_where_its_words_are():
    [block] = transform("$$\nx\n$$\n\n<yap-speak>   One word. Two words.</yap-speak>", max_block_chars=12).blocks

    assert [(chunk.text, ast_text(chunk.ast).strip()) for chunk in block.audio_chunks] == [
        ("One word.", "One word."),
        ("Two words.", "Two words."),
    ]


def test_only_the_annotation_itself_is_left_out_of_the_text():
    doc = transform("$$\nx\n$$\n\n<yap-speak>x</yap-speak>\n\n> First.\n>\n> Second.\n>\n> Third.")

    assert doc.get_audio_blocks() == ["x", "First.", "Second.", "Third."]


@pytest.mark.parametrize(
    "shown, said",
    [("<yap-show>\n$$\ny\n$$\n</yap-show>", ["x"]), ("> [!NOTE] Title\n>\n> $$\n> y\n> $$", ["x", "Title"])],
)
def test_an_equation_after_an_annotated_first_one_does_not_say_its_annotation(shown, said):
    doc = transform(f"$$\nx\n$$\n\n<yap-speak>x</yap-speak>\n\n{shown}")

    assert doc.get_audio_blocks() == said


@pytest.mark.parametrize("quote", ["> ", "> [!NOTE]\n>\n> "])
def test_an_equation_in_a_quote_says_its_annotation(quote):
    [block] = transform(f"{quote}$$\n> x\n> $$\n>\n> <yap-speak>x</yap-speak>").blocks

    [math] = block.blocks
    assert [chunk.text for chunk in math.audio_chunks] == ["x"]


def test_a_note_written_inside_the_text_is_a_note():
    doc = transform("Ten^[two] and x^[three][^1].\n\n[^1]: Named.")

    refs = [node.label for node in doc.blocks[0].ast if node.type == "footnote_ref"]
    notes = {note.label: (ast_text(note.blocks[0].ast), note.has_ref) for note in doc.blocks[-1].items}
    assert refs == ["note-1", "note-2", "1"]
    assert notes == {"note-1": ("two", True), "note-2": ("three", True), "1": ("Named.", True)}


def test_a_numbered_equation_is_shown_and_says_its_annotation():
    doc = transform("Text\n\n$$\nx = 1\n$$ (3)\n\n<yap-speak>x is one</yap-speak>")

    assert [block.type for block in doc.blocks] == ["paragraph", "math"]
    assert doc.blocks[1].content == "x = 1"
    assert doc.get_audio_blocks() == ["Text", "x is one"]


@pytest.mark.parametrize("item", ["- First.\n\n  Second.", "- First.\n\n  Second.\n  - Third."])
def test_paragraphs_of_a_list_item_are_shown_apart(item):
    [block] = transform(item).blocks

    shown = "".join(node.content for node in block.items[0].ast if node.type == "text")
    assert shown.strip() == "First. Second."


def test_a_long_list_item_of_two_paragraphs_shows_what_it_says():
    [block] = transform("- " + "One word. " * 5 + "\n\n  " + "Two words. " * 5, max_block_chars=30).blocks

    for chunk in block.items[0].audio_chunks:
        assert "".join(node.content for node in chunk.ast).strip() == chunk.text


@pytest.mark.parametrize("ref", ["~~struck[^1]~~", "- a\n  - b[^1]"])
def test_a_note_named_only_in_struck_text_or_an_inner_list_has_its_ref(ref):
    [note] = transform(f"{ref}\n\n[^1]: Note.").blocks[-1].items

    assert note.has_ref


def leaves(nodes) -> list[tuple[str, str]]:
    """What is shown, in order: each letter, and each thing that is no text once."""
    found = []
    for node in nodes:
        if node.type in ("text", "code_span", "speak"):
            found += [(node.type, letter) for letter in node.content]
        elif node.type in ("strong", "emphasis", "strikethrough", "link"):
            found += leaves(node.content)
        else:
            found.append((node.type, node.model_dump_json()))
    return found


INLINE = ["$x$", "![A cat](c.png)", "[^1]", "<yap-show>$y$</yap-show>", "word", "word. ", ", ", " ", "`code`", "  \n"]


def test_cutting_a_paragraph_shows_all_of_it_and_nothing_twice():
    rng = random.Random(0)
    wraps = ["{}", "{}", "**{}**", "*a{}b*", "[{}](https://a.b)"]
    cut = 0
    for _ in range(600):
        parts = [rng.choice(wraps).format("".join(rng.choices(INLINE, k=rng.randint(1, 5)))) for _ in range(6)]
        md = "".join(parts) + "\n\n[^1]: Note."
        block = transform(md, max_block_chars=12, min_chunk_size=2).blocks[0]
        if len(block.audio_chunks) > 1:
            cut += 1
            assert leaves(node for chunk in block.audio_chunks for node in chunk.ast) == leaves(block.ast), md
    assert cut > 300


def test_a_long_paragraph_that_starts_with_equations_highlights_the_words_it_says():
    [block] = transform("$x$ $y$ $z$ then. " + "Some words. " * 5, max_block_chars=20, min_chunk_size=5).blocks

    for chunk in block.audio_chunks:
        assert "".join(node.content for node in chunk.ast if node.type == "text").strip() == chunk.text
