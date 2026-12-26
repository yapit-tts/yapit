"""What the blocks of a stored document say, and what reading it costs everyone else."""

import asyncio
import gc
import json
import time
from contextlib import contextmanager

import pytest
from pydantic import ValidationError as Refused

from yapit.gateway.domain_models import Document
from yapit.gateway.exceptions import ValidationError
from yapit.gateway.markdown.models import AudioChunk, ParagraphBlock, StructuredDocument, TextContent
from yapit.gateway.markdown.parser import parse_markdown
from yapit.gateway.spoken_texts import spoken_texts

from .conftest import DEFAULT_TEST_USER
from .test_playback import tab  # noqa: F401

WAR_AND_PEACE_BLOCKS = 21_102
WAR_AND_PEACE_BYTES = 13_123_990


async def stored(session, structured_content: str) -> Document:
    document = Document(user_id=DEFAULT_TEST_USER.id, original_text="", structured_content=structured_content)
    session.add(document)
    await session.commit()
    return document


SENTENCES = " ".join(f"Sentence {i} is *read* aloud, `code` and all." for i in range(30))
EVERY_CONSTRUCT = f"""# A **title**

{SENTENCES}

- one
- two $x$<yap-speak>ex</yap-speak>
  - nested
    1. deeper

    {SENTENCES}

> [!BLUE] Definition
> Quoted text[^late].
>
> - in a quote
>
> > twice quoted

| a | `b` |
|---|---|
| c | ![pixel](p.png) |

```python
audio_chunks = [{{"text": "not spoken", "audio_block_idx": 0}}]
```

$$y^2$$
<yap-speak>y squared</yap-speak>

![A chart of "things" \\ and ünïcödé 🎧](c.png)

---

Text[^1] with <yap-show>shown</yap-show> parts.

[^1]: A note.

    - with a list
[^late]: {SENTENCES}
[^unused]: Nobody refers to it.
"""


@pytest.mark.parametrize(
    "markdown", [EVERY_CONSTRUCT, "", "```\nsilent\n```"], ids=["every construct", "empty", "silent"]
)
async def test_the_blocks_say_what_the_document_says_in_its_order(app, session, markdown):
    made = app.state.document_transformer.transform(parse_markdown(markdown))
    document = await stored(session, made.model_dump_json())

    texts = await spoken_texts(session, document.id)

    assert texts == dict(enumerate(made.get_audio_blocks()))
    assert await spoken_texts(session, document.id, [0, 3, -1, 10_000]) == {i: texts[i] for i in (0, 3) if i in texts}


def paragraph(**fields) -> dict:
    return {"type": "paragraph", "id": "b0", "ast": [{"type": "text", "content": "Hi"}]} | fields


@pytest.mark.parametrize(
    "blocks",
    [
        1,
        None,
        [paragraph(html="Hi", plain_text="Hi", audio_block_idx=0)],
        [paragraph(ast=[{"type": "strong", "content": [{"type": "code", "content": "x"}]}])],
        [{"type": "blockquote", "id": "b0", "blocks": [paragraph(ast=[{"type": "image", "src": "a", "alt": ""}])]}],
        [{"type": "table", "id": "b0", "headers": ["a"], "rows": [["b"]], "audio_chunks": []}],
        [{"type": "table", "id": "b0", "headers": [{"ast": []}], "rows": [[{"ast": []}]], "audio_chunks": []}],
        [{"type": "code", "id": "b0", "content": "x"}, {"type": "image", "id": "b1", "src": "a", "alt": ""}],
        # Indices with a gap, a tie, and out of the document's order
        [
            paragraph(audio_chunks=[{"text": text, "audio_block_idx": idx} for text, idx in chunks])
            for chunks in ([("d", 10), ("b", 2)], [("a", 1), ("c", 2)])
        ],
    ],
)
async def test_an_older_document_is_refused_where_its_structure_no_longer_reads(session, blocks):
    content = json.dumps({"version": "1.0", "blocks": blocks})
    document = await stored(session, content)

    try:
        expected = StructuredDocument.model_validate_json(content).get_audio_blocks()
    except Refused:
        with pytest.raises(ValidationError, match="older version"):
            await spoken_texts(session, document.id)
    else:
        assert await spoken_texts(session, document.id) == dict(enumerate(expected))


@contextmanager
def event_loop_holds(monkeypatch):
    """Collects the processor seconds of each step the event loop takes, which other work on the machine does not lengthen."""
    holds: list[float] = []
    run = asyncio.Handle._run

    def timed(handle):
        start = time.thread_time()
        run(handle)
        holds.append(time.thread_time() - start)

    gc.collect()
    gc.disable()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(asyncio.Handle, "_run", timed)
            yield holds
    finally:
        gc.enable()


async def test_playing_a_book_as_long_as_war_and_peace_holds_up_the_others_no_longer_than_a_short_text(
    session,
    kokoro,
    tab,  # noqa: F811
    monkeypatch,
):
    def text_of(length: int) -> str:
        blocks = [
            ParagraphBlock(
                id=f"b{i}",
                ast=[TextContent(content=said)],
                audio_chunks=[AudioChunk(text=said, audio_block_idx=i, ast=[TextContent(content=said)])],
            )
            for i in range(length)
            for said in [f"Block {i} " + "is read aloud. " * 12]
        ]
        return StructuredDocument(blocks=blocks).model_dump_json()

    book = text_of(WAR_AND_PEACE_BLOCKS)
    assert len(book) > WAR_AND_PEACE_BYTES

    async def longest_hold(document_id, blocks: list[int]) -> float:
        """The shortest of several plays' longest: what one of them met by chance does not count."""
        longest = []
        for block in blocks:
            with event_loop_holds(monkeypatch) as holds:
                tab.play(document_id, block)
                assert (await tab.hear())["status"] == "queued"
            longest.append(max(holds))
        return min(longest)

    short_id, book_id = (await stored(session, text_of(5))).id, (await stored(session, book)).id
    await longest_hold(short_id, [0])  # the first play also fills caches

    short = await longest_hold(short_id, [1, 2, 3, 4])
    long = await longest_hold(book_id, [0, 9_000, 20_000, WAR_AND_PEACE_BLOCKS - 1])

    assert long < 3 * short, f"{long * 1000:.1f} ms against {short * 1000:.1f} ms"
