"""Comprehensive tests for the parser rewrite.

These tests define the expected behavior for the v2 parser with:
- Unified AudioChunk model
- yap-show / yap-speak symmetric tags
- yap-cap for image captions
- Universal max_block_chars splitting

Tests are organized by feature area. Many will FAIL against the current
implementation — they define the target spec for the rewrite.
"""

import pytest

from yapit.gateway.markdown import DocumentTransformer, parse_markdown
from yapit.gateway.markdown.models import (
    ImageBlock,
    ListBlock,
    MathBlock,
)

from .conftest import ast_contains, ast_text

# === TEST DEFAULTS (production values come from env vars) ===

DEFAULT_MAX_BLOCK_CHARS = 250
DEFAULT_SOFT_LIMIT_MULT = 1.3
DEFAULT_MIN_CHUNK_SIZE = 40


def transform(ast, **kwargs):
    return DocumentTransformer(
        max_block_chars=kwargs.get("max_block_chars", DEFAULT_MAX_BLOCK_CHARS),
        soft_limit_mult=kwargs.get("soft_limit_mult", DEFAULT_SOFT_LIMIT_MULT),
        min_chunk_size=kwargs.get("min_chunk_size", DEFAULT_MIN_CHUNK_SIZE),
    ).transform(ast)


# === HELPER FUNCTIONS ===


def get_display_and_tts(markdown: str, **kwargs) -> tuple[list, str]:
    """Transform markdown and return (first block's ast, first block's TTS text)."""
    md_ast = parse_markdown(markdown)
    doc = transform(md_ast, **kwargs)
    block = doc.blocks[0]
    block_ast = getattr(block, "ast", []) or []
    if hasattr(block, "audio_chunks") and block.audio_chunks:
        tts = " ".join(chunk.text for chunk in block.audio_chunks)
    else:
        tts = ""
    return block_ast, tts


def get_audio_texts(markdown: str, **kwargs) -> list[str]:
    """Get all TTS texts from document in order."""
    ast = parse_markdown(markdown)
    doc = transform(ast, **kwargs)
    return doc.get_audio_blocks()


def get_all_audio_chunks(markdown: str, **kwargs):
    """Get all audio chunks from all blocks."""
    ast = parse_markdown(markdown)
    doc = transform(ast, **kwargs)
    chunks = []
    for block in doc.blocks:
        if hasattr(block, "audio_chunks"):
            chunks.extend(block.audio_chunks)
        elif hasattr(block, "items"):  # ListBlock
            for item in block.items:
                if hasattr(item, "audio_chunks"):
                    chunks.extend(item.audio_chunks)
    return chunks


# === 1. MATH BEHAVIOR ===


class TestMathAlwaysSilent:
    """Math contributes nothing to TTS on its own."""

    def test_inline_math_no_tts(self):
        """Inline math without yap-speak produces no TTS."""
        _, tts = get_display_and_tts(r"Value is $x^2$ here.")
        # Math is silent, so TTS should be "Value is  here." (or normalized)
        assert "x^2" not in tts
        assert "Value is" in tts
        assert "here" in tts

    def test_inline_math_displayed(self):
        """Inline math is displayed even without yap-speak."""
        display, _ = get_display_and_tts(r"Value is $x^2$ here.")
        assert ast_contains(display, "math_inline")

    def test_display_math_no_tts(self):
        """Display math without yap-speak produces no TTS."""
        md = "$$E = mc^2$$"
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert isinstance(block, MathBlock)
        # No audio if no yap-speak
        assert len(block.audio_chunks) == 0

    def test_paragraph_only_math_no_audio(self):
        """Paragraph containing only math (no yap-speak) has no audio."""
        audio = get_audio_texts(r"$\alpha$")
        assert audio == [] or audio == [""]


# === 2. YAP-SPEAK TAG ===


class TestYapSpeak:
    """yap-speak content goes to TTS, not display."""

    def test_standalone_yap_speak(self):
        """Standalone yap-speak: spoken but not displayed."""
        display, tts = get_display_and_tts("Text <yap-speak>spoken</yap-speak> more.")
        display_text = ast_text(display)
        assert "spoken" not in display_text
        assert "spoken" in tts
        assert "Text" in display_text and "more" in display_text
        assert "Text" in tts and "more" in tts

    def test_yap_speak_after_math(self):
        """yap-speak after math provides pronunciation."""
        display, tts = get_display_and_tts(r"The $\alpha$<yap-speak>alpha</yap-speak> value.")
        assert ast_contains(display, "math_inline")
        assert "alpha" in tts
        assert "The" in tts and "value" in tts

    def test_multiple_yap_speak_in_paragraph(self):
        """Multiple yap-speak tags accumulate in TTS."""
        _, tts = get_display_and_tts(r"$\alpha$<yap-speak>alpha</yap-speak> and $\beta$<yap-speak>beta</yap-speak>")
        assert "alpha" in tts
        assert "beta" in tts
        assert "and" in tts

    def test_yap_speak_empty(self):
        """Empty yap-speak is valid (contributes nothing)."""
        _, tts = get_display_and_tts("Text <yap-speak></yap-speak> more.")
        assert "Text" in tts
        assert "more" in tts

    def test_yap_speak_with_formatting(self):
        """yap-speak can contain formatting (ignored for TTS, not displayed anyway)."""
        # The content inside yap-speak goes to TTS as plain text
        _, tts = get_display_and_tts("Say <yap-speak>**bold** words</yap-speak> now.")
        assert "bold" in tts or "words" in tts


# === 3. YAP-SHOW TAG ===


class TestYapShow:
    """yap-show content goes to display, not TTS."""

    def test_standalone_yap_show(self):
        """Standalone yap-show: displayed but not spoken."""
        display, tts = get_display_and_tts("Text <yap-show>[1, 2]</yap-show> more.")
        assert "[1, 2]" in ast_text(display)
        assert "[1, 2]" not in tts
        assert "Text" in tts and "more" in tts

    def test_yap_show_with_following_yap_speak(self):
        """yap-show followed by yap-speak: display X, speak Y."""
        display, tts = get_display_and_tts(
            "As <yap-show>(Smith et al.)</yap-show><yap-speak>Smith and colleagues</yap-speak> showed."
        )
        assert "(Smith et al.)" in ast_text(display)
        assert "Smith and colleagues" in tts
        assert "(Smith et al.)" not in tts

    def test_yap_show_creates_display_only_zone(self):
        """Content inside yap-show is excluded from TTS, including nested yap-speak."""
        display, tts = get_display_and_tts("<yap-show>visible <yap-speak>inner</yap-speak></yap-show>")
        assert "visible" in ast_text(display)
        assert "inner" not in tts
        assert "visible" not in tts

    def test_yap_show_with_math_inside(self):
        """Math inside yap-show is displayed but not spoken."""
        display, tts = get_display_and_tts(r"<yap-show>see $\alpha$</yap-show>")
        assert ast_contains(display, "show")
        assert not tts.strip() or "alpha" not in tts

    def test_yap_show_with_links(self):
        """yap-show supports links inside."""
        display, tts = get_display_and_tts("Check <yap-show>[the docs](http://example.com)</yap-show> for details.")
        display_text = ast_text(display)
        assert "the docs" in display_text or "example.com" in display_text
        assert "the docs" not in tts
        assert "Check" in tts and "details" in tts

    def test_block_yap_show_with_blank_line_splits_correctly(self):
        """Block-level yap-show with blank line inside doesn't eat rest of document.

        When a block-level <yap-show> contains a blank line, markdown-it splits it:
        - Opening tag + content before blank → html_block
        - Content after blank + close tag → paragraph with html_inline </yap-show>

        The transformer must detect </yap-show> as html_inline inside the paragraph
        and close the accumulation. Otherwise, all subsequent content becomes
        display-only (no audio).
        """
        md = """\
<yap-show>
Footnote text here.

Conference info.
</yap-show>

## Introduction

Regular paragraph with audio content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        audio = doc.get_audio_blocks()

        # The heading and paragraph AFTER </yap-show> must have audio
        assert any("Introduction" in t for t in audio), f"Heading after yap-show block lost audio. Got: {audio}"
        assert any("Regular paragraph" in t for t in audio), f"Paragraph after yap-show block lost audio. Got: {audio}"

        # Content inside yap-show should NOT have audio
        assert not any("Footnote" in t for t in audio)
        assert not any("Conference" in t for t in audio)

    def test_block_yap_show_blank_line_preserves_audio_indices(self):
        """Audio indices stay sequential after a blank-line-split yap-show block."""
        md = """\
# Title

<yap-show>
Display only content.

More display only.
</yap-show>

## Section One

First paragraph.

## Section Two

Second paragraph.
"""
        chunks = get_all_audio_chunks(md)
        indices = [c.audio_block_idx for c in chunks]
        assert indices == list(range(len(indices))), f"Audio indices not sequential: {indices}"
        # Should have audio for: Title, Section One, First paragraph, Section Two, Second paragraph
        assert len(chunks) >= 5, f"Expected at least 5 audio chunks, got {len(chunks)}"


# === 4. YAP-CAP TAG (IMAGE CAPTIONS) ===


class TestYapCap:
    """yap-cap provides caption for preceding image."""

    def test_image_with_caption(self):
        """Basic image caption extraction."""
        md = "![alt text](img.png)<yap-cap>Figure 1 caption</yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert isinstance(block, ImageBlock)
        audio = doc.get_audio_blocks()
        assert audio and "Figure 1 caption" in audio[0]

    def test_caption_used_for_tts(self):
        """Caption is used for TTS (not alt text when caption present)."""
        md = "![alt](img.png)<yap-cap>The caption</yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert "The caption" in audio[0] if audio else False

    def test_caption_with_math_and_yap_speak(self):
        """Caption with math uses yap-speak for TTS."""
        md = r"![](img.png)<yap-cap>Shows $\beta$<yap-speak>beta</yap-speak> values</yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert isinstance(block, ImageBlock)
        # AST has math node
        chunk_ast = [n for c in block.audio_chunks for n in c.ast]
        assert ast_contains(chunk_ast, "math_inline")
        audio = doc.get_audio_blocks()
        assert audio and "beta" in audio[0]

    def test_caption_with_yap_show(self):
        """Caption can contain yap-show for display-only refs."""
        md = "![](img.png)<yap-cap>Result <yap-show>[1]</yap-show> analysis</yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        # [1] is in AST (ShowContent) but not in TTS
        chunk_ast = [n for c in block.audio_chunks for n in c.ast]
        assert "[1]" in ast_text(chunk_ast)
        audio = doc.get_audio_blocks()
        assert audio and "[1]" not in audio[0]
        assert "Result" in audio[0] and "analysis" in audio[0]

    def test_caption_with_show_and_speak(self):
        """Caption with yap-show + yap-speak composition."""
        md = "![](img.png)<yap-cap>From <yap-show>(Smith, 2020)</yap-show><yap-speak>Smith</yap-speak></yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        chunk_ast = [n for c in block.audio_chunks for n in c.ast]
        assert "(Smith, 2020)" in ast_text(chunk_ast)
        audio = doc.get_audio_blocks()
        assert audio and "Smith" in audio[0]
        assert "(Smith, 2020)" not in audio[0]


# === 5. TAG COMPOSITION ===


class TestTagComposition:
    """Complex combinations of yap tags."""

    def test_show_speak_adjacent(self):
        """Adjacent yap-show and yap-speak produce display/speak split."""
        display, tts = get_display_and_tts("<yap-show>DISPLAY</yap-show><yap-speak>SPEAK</yap-speak>")
        display_text = ast_text(display)
        assert "DISPLAY" in display_text
        assert "DISPLAY" not in tts
        assert "SPEAK" in tts
        assert "SPEAK" not in display_text

    def test_math_show_speak_chain(self):
        """Complex: math followed by show+speak."""
        md = r"$x$<yap-show>=$y$</yap-show><yap-speak>x equals y</yap-speak>"
        display, tts = get_display_and_tts(md)
        display_text = ast_text(display)
        assert "=" in display_text or "y" in display_text
        assert "x equals y" in tts

    def test_nested_in_caption(self):
        """Full nesting in caption: math + show + speak."""
        md = "![](img.png)<yap-cap>Fig 1: $\\alpha$<yap-speak>alpha</yap-speak> <yap-show>[1]</yap-show></yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        # Caption AST includes math and [1]
        chunk_ast = [n for c in block.audio_chunks for n in c.ast]
        assert ast_contains(chunk_ast, "math_inline")
        assert "[1]" in ast_text(chunk_ast)
        # TTS: "Fig 1: alpha" (no [1], math replaced)
        audio = doc.get_audio_blocks()
        assert audio
        assert "alpha" in audio[0]
        assert "[1]" not in audio[0]


# === 6. AUDIO CHUNK MODEL ===


class TestAudioChunkModel:
    """Blocks have audio_chunks list instead of single audio_block_idx."""

    def test_paragraph_has_audio_chunks(self):
        """ParagraphBlock has audio_chunks attribute."""
        ast = parse_markdown("Hello world")
        doc = transform(ast)
        block = doc.blocks[0]
        assert hasattr(block, "audio_chunks")
        assert len(block.audio_chunks) == 1
        assert block.audio_chunks[0].text == "Hello world"

    def test_short_paragraph_single_chunk(self):
        """Short paragraph produces single audio chunk."""
        ast = parse_markdown("Short text.")
        doc = transform(ast, max_block_chars=1000)
        block = doc.blocks[0]
        assert len(block.audio_chunks) == 1

    def test_list_items_have_audio_chunks(self):
        """ListItem has audio_chunks attribute."""
        ast = parse_markdown("- Item one\n- Item two")
        doc = transform(ast)
        block = doc.blocks[0]
        assert isinstance(block, ListBlock)
        assert hasattr(block.items[0], "audio_chunks")
        assert len(block.items[0].audio_chunks) >= 1

    def test_image_has_audio_chunks(self):
        """ImageBlock has audio_chunks for caption."""
        md = "![alt](img.png)<yap-cap>Caption text</yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert isinstance(block, ImageBlock)
        assert hasattr(block, "audio_chunks")
        assert len(block.audio_chunks) == 1
        assert "Caption" in block.audio_chunks[0].text


# === 7. SPLITTING (max_block_chars) ===


class TestUniversalSplitting:
    """All audio content respects max_block_chars."""

    def test_paragraph_splits_into_chunks(self):
        """Long paragraph splits into multiple audio chunks."""
        text = "First sentence here. Second sentence here. Third sentence here."
        ast = parse_markdown(text)
        doc = transform(ast, max_block_chars=30)
        block = doc.blocks[0]
        assert len(block.audio_chunks) > 1
        # Each chunk should be under limit (approximately)
        for chunk in block.audio_chunks:
            assert len(chunk.text) <= 50  # Allow some flexibility

    def test_split_paragraph_single_display_block(self):
        """Split paragraph is still ONE display block (not multiple)."""
        text = "First sentence here. Second sentence here. Third sentence here."
        ast = parse_markdown(text)
        doc = transform(ast, max_block_chars=30)
        # Only one block in the list
        para_blocks = [b for b in doc.blocks if b.type == "paragraph"]
        assert len(para_blocks) == 1

    def test_list_item_splits(self):
        """Long list item splits into multiple audio chunks."""
        md = "- This is a very long list item. It contains multiple sentences. And should split."
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=30)
        block = doc.blocks[0]
        assert isinstance(block, ListBlock)
        item = block.items[0]
        assert len(item.audio_chunks) > 1

    def test_image_caption_splits(self):
        """Long image caption splits into multiple audio chunks."""
        md = "![](img.png)<yap-cap>This is a very long caption. It has multiple sentences. And should split properly.</yap-cap>"
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=30)
        block = doc.blocks[0]
        assert isinstance(block, ImageBlock)
        assert len(block.audio_chunks) > 1

    def test_audio_indices_sequential(self):
        """Audio chunk indices are assigned sequentially across blocks."""
        md = "First para. Second sentence.\n\n- List item one.\n- List item two."
        chunks = get_all_audio_chunks(md, max_block_chars=20)
        indices = [c.audio_block_idx for c in chunks]
        # Should be sequential: 0, 1, 2, ...
        assert indices == list(range(len(indices)))

    def test_split_preserves_formatting(self):
        """Splitting preserves bold/italic formatting in each chunk."""
        text = "This has **bold text** in it. And more **bold** in second sentence."
        ast = parse_markdown(text)
        doc = transform(ast, max_block_chars=40)
        block = doc.blocks[0]
        if len(block.audio_chunks) > 1:
            assert any(ast_contains(chunk.ast, "strong") for chunk in block.audio_chunks)


# === 8. EDGE CASES & MALFORMED INPUT ===


class TestEdgeCases:
    """Graceful handling of edge cases and malformed input."""

    def test_unclosed_yap_speak(self):
        """Unclosed yap-speak is treated as text."""
        display, tts = get_display_and_tts("Text <yap-speak>unclosed")
        assert "Text" in tts or "Text" in ast_text(display)

    def test_unclosed_yap_show(self):
        """Unclosed yap-show is treated as text."""
        display, tts = get_display_and_tts("Text <yap-show>unclosed")
        assert "Text" in tts or "Text" in ast_text(display)

    def test_unclosed_yap_cap(self):
        """Unclosed yap-cap is treated as text."""
        md = "![](img.png)<yap-cap>unclosed caption"
        ast = parse_markdown(md)
        doc = transform(ast)
        # Should not crash
        assert len(doc.blocks) >= 1

    def test_nested_same_tags(self):
        """Nested same tags treated as text (undefined behavior)."""
        get_display_and_tts("<yap-show><yap-show>x</yap-show></yap-show>")

    def test_empty_tags(self):
        """Empty tags are valid."""
        get_display_and_tts("<yap-show></yap-show><yap-speak></yap-speak>")

    def test_tags_with_only_whitespace(self):
        """Tags with only whitespace inside."""
        get_display_and_tts("<yap-show>   </yap-show>")

    def test_double_spaces_normalized(self):
        """Double spaces from tag removal are normalized (if implemented)."""
        _, tts = get_display_and_tts("Text <yap-show>X</yap-show> more.")
        # Either "Text  more" or "Text more" is acceptable
        assert "Text" in tts and "more" in tts


# === 9. DISPLAY MATH WITH YAP-SPEAK ===


class TestDisplayMath:
    """Display math ($$...$$) with yap-speak."""

    def test_display_math_with_yap_speak_next_line(self):
        """Display math followed by yap-speak on next line."""
        md = "$$E = mc^2$$\n<yap-speak>E equals m c squared</yap-speak>"
        ast = parse_markdown(md)
        doc = transform(ast)
        # Should have math block with TTS
        math_blocks = [b for b in doc.blocks if b.type == "math"]
        assert len(math_blocks) == 1
        audio = doc.get_audio_blocks()
        assert audio and "E equals" in audio[0]

    def test_display_math_with_blank_line_before_speak(self):
        """Blank line between math and yap-speak."""
        md = "$$E = mc^2$$\n\n<yap-speak>E equals m c squared</yap-speak>"
        ast = parse_markdown(md)
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert audio and "E equals" in audio[0]

    def test_consecutive_display_math(self):
        """Multiple display math blocks each with yap-speak."""
        md = "$$eq1$$\n<yap-speak>equation one</yap-speak>\n\n$$eq2$$\n<yap-speak>equation two</yap-speak>"
        ast = parse_markdown(md)
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert len(audio) == 2
        assert "equation one" in audio[0]
        assert "equation two" in audio[1]


# === 10. BASIC BLOCK TYPES (HAPPY PATHS) ===


class TestBasicBlockTypes:
    """Basic block types produce expected audio/display behavior."""

    def test_plain_paragraph_has_audio(self):
        """Plain paragraph without tags has audio."""
        ast = parse_markdown("Just a normal paragraph.")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert audio == ["Just a normal paragraph."]

    def test_heading_has_audio(self):
        """Headings have audio."""
        ast = parse_markdown("# My Heading")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert "My Heading" in audio

    def test_multiple_list_items_each_have_audio(self):
        """Each list item gets its own audio chunk."""
        ast = parse_markdown("- Item A\n- Item B\n- Item C")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert "Item A" in audio
        assert "Item B" in audio
        assert "Item C" in audio
        assert len(audio) == 3

    def test_code_block_no_audio(self):
        """Code blocks have no audio."""
        ast = parse_markdown("```python\nprint('hi')\n```")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert audio == []

    def test_table_no_audio(self):
        """Tables have no audio."""
        ast = parse_markdown("| A | B |\n|---|---|\n| 1 | 2 |")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert audio == []

    def test_hr_no_audio(self):
        """Horizontal rules have no audio."""
        ast = parse_markdown("---")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert audio == []

    def test_blockquote_nested_has_audio(self):
        """Blockquote's nested content has audio."""
        ast = parse_markdown("> This is quoted text.")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert "This is quoted text." in audio

    def test_image_with_alt_has_audio(self):
        """Image with alt text (no caption) uses alt for audio."""
        ast = parse_markdown("![A cute cat](cat.png)")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert "A cute cat" in audio

    def test_image_without_alt_no_audio(self):
        """Image without alt text has no audio."""
        ast = parse_markdown("![](img.png)")
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert audio == []

    @pytest.mark.parametrize("alt", ["PIC", "pic", "image", "image1", "Image 3", "IMG"])
    def test_image_with_placeholder_alt_no_audio(self, alt):
        """Alt text a conversion tool writes on every image is not read out."""
        doc = transform(parse_markdown(f"![{alt}](fig.png)"))
        assert doc.get_audio_blocks() == []
        assert isinstance(doc.blocks[0], ImageBlock)
        assert doc.blocks[0].alt == ""

    @pytest.mark.parametrize("alt", ["Figure 4", "Image of a skull", "Pictures from Picbreeder"])
    def test_image_alt_that_starts_like_a_placeholder_has_audio(self, alt):
        doc = transform(parse_markdown(f"![{alt}](fig.png)"))
        assert doc.get_audio_blocks() == [alt]

    @pytest.mark.parametrize(
        "md",
        [
            "[![A cute cat](cat.png?w=50)](https://example.com/cat)",
            "[![A cute cat](cat.png?w=50)](https://example.com/cat)<yap-cap>A cute cat</yap-cap>",
        ],
    )
    def test_link_wrapped_image_is_the_bare_image_block(self, md):
        bare = transform(parse_markdown(md.replace("[![", "![").replace("](https://example.com/cat)", "")))
        doc = transform(parse_markdown(md))
        assert isinstance(doc.blocks[0], ImageBlock)
        assert doc.blocks[0] == bare.blocks[0]

    @pytest.mark.parametrize(
        "md",
        [
            "[![A cute cat](cat.png) and a dog](https://example.com/cat)",
            "[![A cute cat](cat.png)](https://example.com/cat) and a dog",
        ],
    )
    def test_link_holding_an_image_and_text_stays_a_paragraph(self, md):
        doc = transform(parse_markdown(md))
        assert not isinstance(doc.blocks[0], ImageBlock)
        assert ast_contains(doc.blocks[0].ast, "inline_image")

    def test_inline_image_with_placeholder_alt_is_silent(self):
        """A linked video thumbnail above its title reads only the title."""
        md = "[![pic](thumb.jpg)](https://youtu.be/x)  \n[AI is SO Smart](https://youtu.be/x)"
        doc = transform(parse_markdown(md))
        assert doc.get_audio_blocks() == ["AI is SO Smart"]
        assert ast_contains(doc.blocks[0].ast, "inline_image")

    def test_bold_italic_in_paragraph(self):
        """Formatting in paragraph preserved in display, stripped for TTS."""
        display, tts = get_display_and_tts("This is **bold** and *italic* text.")
        assert ast_contains(display, "strong")
        assert ast_contains(display, "emphasis")
        assert tts == "This is bold and italic text."

    def test_link_in_paragraph(self):
        """Links preserved in display, text used for TTS."""
        display, tts = get_display_and_tts("Visit [Google](https://google.com) now.")
        assert ast_contains(display, "link")
        assert tts == "Visit Google now."


# === 11. INTEGRATION: FULL DOCUMENT ===


class TestFullDocument:
    """Complete documents with multiple features."""

    def test_academic_paragraph(self):
        """Academic-style paragraph with math and citations."""
        md = (
            "As shown by <yap-show>(Smith, 2020)</yap-show><yap-speak>Smith</yap-speak>, "
            "the value $\\alpha$<yap-speak>alpha</yap-speak> is crucial "
            "<yap-show>[1, 2]</yap-show>."
        )
        display, tts = get_display_and_tts(md)
        display_text = ast_text(display)
        assert "(Smith, 2020)" in display_text
        assert "[1, 2]" in display_text
        assert "Smith" in tts
        assert "alpha" in tts
        assert "[1, 2]" not in tts
        assert "(Smith, 2020)" not in tts

    def test_figure_with_complex_caption(self):
        """Figure with caption containing math, refs, and formatting."""
        md = (
            "![Neural network diagram](img.png)<yap-cap>"
            "**Figure 1**: Architecture showing $\\lambda$<yap-speak>lambda</yap-speak> "
            "regularization <yap-show>(cf. [3])</yap-show>"
            "</yap-cap>"
        )
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert isinstance(block, ImageBlock)
        # Caption AST has everything
        chunk_ast = [n for c in block.audio_chunks for n in c.ast]
        assert "Figure 1" in ast_text(chunk_ast)
        assert "(cf. [3])" in ast_text(chunk_ast)
        audio = doc.get_audio_blocks()
        assert audio
        assert "lambda" in audio[0]
        assert "[3]" not in audio[0]

    def test_mixed_content_document(self):
        """Document with headings, paragraphs, math, images."""
        md = """# Introduction

The $\\alpha$<yap-speak>alpha</yap-speak> coefficient matters.

![Chart](fig.png)<yap-cap>Results for $\\beta$<yap-speak>beta</yap-speak></yap-cap>

## Methods

We used standard approaches <yap-show>[1-5]</yap-show>.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        # Should have audio for: heading, paragraph, image caption, heading, paragraph
        assert len(audio) >= 4
        # Check math replacements worked
        full_audio = " ".join(audio)
        assert "alpha" in full_audio
        assert "beta" in full_audio
        assert "[1-5]" not in full_audio


# === CALLOUTS ===


class TestCallouts:
    """Tests for callout blockquotes: > [!COLOR] Title"""

    def test_basic_callout_blue(self):
        """Basic blue callout with title."""
        md = """> [!BLUE] Definition 1.2
> A **group** is a set with a binary operation.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        assert len(doc.blocks) == 1
        block = doc.blocks[0]
        assert block.type == "blockquote"
        assert block.callout_type == "BLUE"
        assert block.callout_title == "Definition 1.2"
        # Title should have audio
        assert len(block.audio_chunks) == 1
        assert block.audio_chunks[0].text == "Definition 1.2"
        # Content should be in nested blocks
        assert len(block.blocks) == 1
        assert block.blocks[0].type == "paragraph"

    def test_callout_all_colors(self):
        """All valid callout colors are recognized."""
        colors = ["BLUE", "GREEN", "PURPLE", "RED", "YELLOW", "TEAL", "GRAY"]
        for color in colors:
            md = f"> [!{color}] Test\n> Content"
            ast = parse_markdown(md)
            doc = transform(ast)
            block = doc.blocks[0]
            assert block.callout_type == color, f"Failed for {color}"

    def test_callout_case_insensitive(self):
        """Callout color detection is case-insensitive."""
        md = """> [!blue] Title
> Content
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert block.callout_type == "BLUE"

    def test_callout_without_title(self):
        """Callout with color but no title."""
        md = """> [!GREEN]
> This is a green callout without a title.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert block.callout_type == "GREEN"
        assert block.callout_title is None
        # No title = no audio on the blockquote itself
        assert len(block.audio_chunks) == 0
        # Content still present
        assert len(block.blocks) == 1

    def test_callout_unknown_type_defaults_to_blue(self):
        """Unknown callout type defaults to BLUE (matches Obsidian behavior)."""
        md = """> [!ORANGE] Not a standard type
> Content
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert block.callout_type == "BLUE"
        assert block.callout_title == "Not a standard type"

    def test_callout_obsidian_semantic_types(self):
        """Obsidian semantic callout types map to correct colors."""
        cases = {
            "note": "BLUE",
            "info": "BLUE",
            "todo": "BLUE",
            "tip": "TEAL",
            "hint": "TEAL",
            "important": "TEAL",
            "abstract": "TEAL",
            "summary": "TEAL",
            "tldr": "TEAL",
            "success": "GREEN",
            "check": "GREEN",
            "done": "GREEN",
            "question": "YELLOW",
            "warning": "YELLOW",
            "caution": "YELLOW",
            "failure": "RED",
            "danger": "RED",
            "error": "RED",
            "bug": "RED",
            "example": "PURPLE",
            "quote": "GRAY",
            "cite": "GRAY",
        }
        for semantic_type, expected_color in cases.items():
            md = f"> [!{semantic_type}] Title\n> Content"
            ast = parse_markdown(md)
            doc = transform(ast)
            block = doc.blocks[0]
            assert block.callout_type == expected_color, (
                f"[!{semantic_type}] → expected {expected_color}, got {block.callout_type}"
            )

    def test_regular_blockquote_unchanged(self):
        """Regular blockquote without callout marker."""
        md = """> This is a regular quote.
> With multiple lines.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert block.callout_type is None
        assert block.callout_title is None
        assert len(block.audio_chunks) == 0

    def test_callout_nested_content(self):
        """Callout with nested blocks (list, code, etc.)."""
        md = """> [!PURPLE] Remark
> Key points:
> - First point
> - Second point
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert block.callout_type == "PURPLE"
        assert block.callout_title == "Remark"
        # Should have paragraph + list
        assert len(block.blocks) >= 1

    def test_callout_title_with_formatting(self):
        """Callout title can contain inline formatting."""
        md = """> [!RED] **Important** Warning
> Be careful!
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        assert block.callout_type == "RED"
        # Title should include the formatted text
        assert "Important" in (block.callout_title or "")
        assert "Warning" in (block.callout_title or "")

    def test_callout_content_has_audio(self):
        """Content inside callout has audio."""
        md = """> [!BLUE] Definition
> A vector space is a set V.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        block = doc.blocks[0]
        # Title audio
        assert block.audio_chunks[0].text == "Definition"
        # Content audio (in nested paragraph)
        assert len(block.blocks) == 1
        content_block = block.blocks[0]
        assert len(content_block.audio_chunks) == 1
        assert "vector space" in content_block.audio_chunks[0].text


# === FOOTNOTES ===


class TestFootnotes:
    """Tests for footnotes: [^label] refs and [^label]: content definitions."""

    def test_basic_footnote(self):
        """Basic footnote with ref and content."""
        md = """This has a footnote[^1].

[^1]: This is the footnote content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        # Should have paragraph + footnotes block
        assert len(doc.blocks) == 2
        assert doc.blocks[0].type == "paragraph"
        assert doc.blocks[1].type == "footnotes"

        # Check footnotes block
        footnotes = doc.blocks[1]
        assert len(footnotes.items) == 1
        assert footnotes.items[0].label == "1"
        assert footnotes.items[0].has_ref is True

    def test_footnote_ref_in_paragraph_ast(self):
        """Footnote ref appears in paragraph AST."""
        md = """Text with[^1] footnote.

[^1]: Content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        para = doc.blocks[0]
        assert ast_contains(para.ast, "footnote_ref")

    def test_footnote_ref_silent_in_tts(self):
        """Footnote ref does not contribute to TTS."""
        md = """This has a footnote[^1] in the middle.

[^1]: Content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        para = doc.blocks[0]
        tts = " ".join(chunk.text for chunk in para.audio_chunks)
        # Should not contain the footnote marker
        assert "[^1]" not in tts
        assert "[1]" not in tts
        # Should contain the surrounding text
        assert "footnote" in tts
        assert "middle" in tts

    def test_footnote_content_has_audio(self):
        """Footnote content should have audio."""
        md = """Text[^1].

[^1]: This footnote has important content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        footnotes = doc.blocks[1]
        item = footnotes.items[0]
        # Footnote content is in nested blocks
        assert len(item.blocks) == 1
        content_para = item.blocks[0]
        assert len(content_para.audio_chunks) == 1
        assert "important content" in content_para.audio_chunks[0].text

    def test_footnote_content_in_get_audio_blocks(self):
        """Footnote content should appear in get_audio_blocks()."""
        md = """Text[^1].

[^1]: Footnote audio.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        audio = doc.get_audio_blocks()
        assert any("Footnote audio" in text for text in audio)

    def test_named_footnote(self):
        """Footnote with named label."""
        md = """Reference[^note] here.

[^note]: Named footnote content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        footnotes = doc.blocks[1]
        assert footnotes.items[0].label == "note"

    def test_multiple_footnotes(self):
        """Multiple footnotes in same document."""
        md = """First[^1] and second[^2].

[^1]: First footnote.

[^2]: Second footnote.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        footnotes = doc.blocks[1]
        assert len(footnotes.items) == 2
        assert footnotes.items[0].label == "1"
        assert footnotes.items[1].label == "2"

    def test_footnote_ref_without_content_is_literal(self):
        """Footnote ref without matching content is kept as literal text.

        markdown-it-footnote validates at parse time - refs without content
        are left as literal text, not parsed as footnote_ref nodes.
        """
        md = """Text with orphan ref[^missing].
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        para = doc.blocks[0]
        assert "[^missing]" in ast_text(para.ast)
        # No footnotes block (no valid footnotes)
        assert len(doc.blocks) == 1

    def test_footnote_content_without_ref_is_ignored(self):
        """Footnote content without matching ref is ignored by markdown-it.

        markdown-it-footnote validates at parse time - content without refs
        is not included in the output.
        """
        md = """Regular text without refs.

[^orphan]: Orphan footnote content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        # Should only have the paragraph, no footnotes block
        assert len(doc.blocks) == 1
        assert doc.blocks[0].type == "paragraph"

    def test_footnote_duplicate_label_last_wins(self):
        """Duplicate footnote labels: last definition wins (markdown-it behavior).

        markdown-it-footnote replaces earlier definitions with later ones.
        True collision handling (for per-page processing) happens at the
        document merge layer, not the parser layer.
        """
        md = """First ref[^1].

[^1]: First content.

[^1]: Second content (replaces first).
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        footnotes = doc.blocks[1]
        # Only one footnote (second definition replaced first)
        assert len(footnotes.items) == 1
        assert footnotes.items[0].label == "1"
        # Content should be from the last definition
        content = footnotes.items[0].blocks[0]
        assert "Second content" in content.audio_chunks[0].text

    def test_footnote_in_ast(self):
        """FootnoteRefContent appears in paragraph AST."""
        md = """Text[^1].

[^1]: Content.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        para = doc.blocks[0]
        # Find FootnoteRefContent in AST
        has_footnote_ref = any(hasattr(node, "type") and node.type == "footnote_ref" for node in para.ast)
        assert has_footnote_ref


# === 12. ZERO-LENGTH ELEMENTS AT CHUNK BOUNDARIES ===


class TestZeroLengthAtBoundaries:
    """0-length elements (footnote refs, math) at chunk split boundaries.

    These elements have 0 TTS length but must still appear in the display HTML.
    When splitting long paragraphs, they can end up exactly at chunk boundaries
    and must not be dropped.
    """

    def test_footnote_ref_at_end_of_split_paragraph(self):
        """Footnote ref at the very end of a split paragraph is preserved.

        This is the primary bug case: a 671-char paragraph ending with [^1]
        would split into chunks, and the footnote ref at position 671 was
        being dropped because `pos >= end` caused an early break.
        """
        # Create text long enough to split, ending with footnote
        long_text = "A" * 100 + " " + "B" * 100 + " " + "C" * 100
        md = f"""{long_text}.[^1]

[^1]: Footnote content here.
"""
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=150)  # Force split
        para = doc.blocks[0]

        # Paragraph should be split
        assert len(para.audio_chunks) > 1, "Paragraph should split into multiple chunks"

        # Footnote ref must appear in some chunk's AST
        all_chunk_ast = [node for chunk in para.audio_chunks for node in chunk.ast]
        assert ast_contains(all_chunk_ast, "footnote_ref"), "Footnote ref missing from split paragraph"

    def test_footnote_ref_at_start_of_paragraph(self):
        """Footnote ref at the very start of a paragraph is preserved."""
        md = """[^1]Start of paragraph with more text here.

[^1]: Footnote at start.
"""
        ast = parse_markdown(md)
        doc = transform(ast)
        para = doc.blocks[0]
        assert ast_contains(para.ast, "footnote_ref")

    def test_math_at_end_of_split_paragraph(self):
        """Math at the end of a split paragraph is preserved."""
        long_text = "A" * 100 + " " + "B" * 100 + " " + "C" * 100
        md = f"{long_text} $x^2$"
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=150)
        para = doc.blocks[0]

        assert len(para.audio_chunks) > 1, "Paragraph should split"
        all_chunk_ast = [node for chunk in para.audio_chunks for node in chunk.ast]
        assert ast_contains(all_chunk_ast, "math_inline")

    def test_math_at_start_of_split_paragraph(self):
        """Math at the start of a split paragraph is preserved."""
        long_text = "B" * 100 + " " + "C" * 100 + " " + "D" * 100
        md = f"$x^2$ {long_text}"
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=150)
        para = doc.blocks[0]

        assert len(para.audio_chunks) > 1, "Paragraph should split"
        all_chunk_ast = [node for chunk in para.audio_chunks for node in chunk.ast]
        assert ast_contains(all_chunk_ast, "math_inline")

    def test_multiple_footnotes_in_split_paragraph(self):
        """Multiple footnotes across a split paragraph are all preserved."""
        text_a = "A" * 80
        text_b = "B" * 80
        text_c = "C" * 80
        md = f"""{text_a}[^1] {text_b}[^2] {text_c}[^3]

[^1]: First.
[^2]: Second.
[^3]: Third.
"""
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=100)
        para = doc.blocks[0]

        # All three footnote refs should be across chunk ASTs
        all_chunk_ast = [node for chunk in para.audio_chunks for node in chunk.ast]
        ref_count = sum(1 for node in all_chunk_ast if hasattr(node, "type") and node.type == "footnote_ref")
        assert ref_count == 3, f"Expected 3 footnote refs, got {ref_count}"

    def test_footnote_ref_between_chunks(self):
        """Footnote ref exactly at a chunk boundary (between words) is preserved."""
        # Construct so footnote falls exactly at chunk boundary
        text_before = "Word " * 25  # ~125 chars
        text_after = "more " * 25  # ~125 chars
        md = f"""{text_before}[^1]{text_after}

[^1]: Middle footnote.
"""
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=130)
        para = doc.blocks[0]
        all_chunk_ast = [node for chunk in para.audio_chunks for node in chunk.ast]
        assert ast_contains(all_chunk_ast, "footnote_ref")

    def test_math_with_yap_speak_at_boundary(self):
        """Math followed by yap-speak at chunk boundary works correctly."""
        long_text = "A" * 150
        md = f"{long_text} $E=mc^2$<yap-speak>E equals m c squared</yap-speak> more text here."
        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=160)
        para = doc.blocks[0]

        assert ast_contains(para.ast, "math_inline")
        tts_text = " ".join(c.text for c in para.audio_chunks)
        assert "E equals m c squared" in tts_text

    def test_consecutive_zero_length_elements(self):
        """Multiple 0-length elements in sequence are all preserved."""
        md = """Text $a$ $b$ $c$ end.

More text[^1][^2] here.

[^1]: First.
[^2]: Second.
"""
        ast = parse_markdown(md)
        doc = transform(ast)

        # First paragraph should have all three math elements
        para1 = doc.blocks[0]
        math_nodes = [n for n in para1.ast if hasattr(n, "type") and n.type == "math_inline"]
        assert len(math_nodes) == 3

        # Second paragraph should have both footnote refs
        para2 = doc.blocks[1]
        ref_nodes = [n for n in para2.ast if hasattr(n, "type") and n.type == "footnote_ref"]
        assert len(ref_nodes) == 2

    def test_yap_show_at_end_of_split_paragraph(self):
        """yap-show content at end of split paragraph is preserved.

        This was a real bug: long paragraphs ending with <yap-show>[link](url)</yap-show>
        would lose the link because ShowContent wasn't tracked in the AST.
        """
        # Long text that forces splitting, ending with yap-show wrapped link
        long_text = "A" * 300
        md = f"{long_text} Project website: <yap-show>[https://example.com](https://example.com)</yap-show>"

        ast = parse_markdown(md)
        doc = transform(ast, max_block_chars=200)

        para = doc.blocks[0]
        assert "Project website" in ast_text(para.ast)

        # ShowContent with link should be in AST
        all_chunk_ast = [node for chunk in para.audio_chunks for node in chunk.ast]
        assert ast_contains(all_chunk_ast, "show"), "yap-show content should be in chunk AST"

        # Link should NOT be in TTS
        tts_text = " ".join(c.text for c in para.audio_chunks)
        assert "example.com" not in tts_text, "yap-show content should not be in TTS"


# === KNOWN LIMITATIONS ===


class TestKnownLimitations:
    """Tests documenting known parser limitations.

    These are xfail tests — they define correct behavior that we don't support yet.
    When we hit a real-world case that needs one of these, we can implement the fix.
    """

    import pytest

    @pytest.mark.xfail(reason="yap-tags inside nested inline elements not supported")
    def test_yap_speak_inside_link(self):
        """yap-speak inside link text should be TTS-only.

        Currently broken: yap-speak content appears in both display AND TTS
        because recursive HTML/TTS extraction doesn't track yap-tag state.
        """
        md = "[click <yap-speak>here for more</yap-speak>](https://example.com)"
        display, tts = get_display_and_tts(md)
        display_text = ast_text(display)

        assert "here for more" not in display_text, "yap-speak content should not display"
        assert "click" in display_text
        assert "click here for more" in tts

    @pytest.mark.xfail(reason="yap-tags inside nested inline elements not supported")
    def test_yap_show_inside_link(self):
        """yap-show inside link text should be display-only.

        Currently broken: yap-show content appears in both display AND TTS.
        """
        md = "[visible <yap-show>(ref)</yap-show>](url)"
        display, tts = get_display_and_tts(md)
        display_text = ast_text(display)

        assert "(ref)" in display_text
        assert "(ref)" not in tts, "yap-show content should not be in TTS"

    @pytest.mark.xfail(reason="yap-tags inside nested inline elements not supported")
    def test_yap_speak_inside_strong_inside_link(self):
        """Deeply nested yap-speak should still work.

        Currently broken at any nesting level inside container elements.
        """
        md = "[**bold <yap-speak>spoken</yap-speak>**](url)"
        display, tts = get_display_and_tts(md)
        display_text = ast_text(display)

        assert "spoken" not in display_text, "yap-speak content should not display"
        assert "bold spoken" in tts

    @pytest.mark.xfail(reason="callout titles are plain strings, footnote refs get stripped")
    def test_footnote_in_callout_title(self):
        """Footnote refs in callout titles should be preserved.

        Currently not supported: callout_title is extracted as plain text,
        so footnote refs like [^1] are silently stripped instead of being
        rendered as superscript links.
        """
        md = """> [!BLUE] Important Note[^1]
> Some content here.

[^1]: This is a footnote.
"""
        ast = parse_markdown(md)
        doc = transform(ast)

        callout = doc.blocks[0]

        # Footnote ref should be preserved in the callout title
        # Currently FAILS: callout_title becomes "Important Note" (ref stripped)
        assert "[^1]" in callout.callout_title
