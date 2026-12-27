"""What the blocks of a stored document say, and what reading it costs everyone else."""

import asyncio
import gc
import json
import time
from contextlib import contextmanager

import pytest
from pydantic import ValidationError as PydanticValidationError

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


def table(cell) -> dict:
    return {"type": "table", "id": "b0", "headers": [cell], "rows": [[cell]], "audio_chunks": []}


async def of_blocks(session, blocks) -> Document:
    return await stored(session, json.dumps({"version": "1.0", "blocks": blocks}))


@pytest.mark.parametrize(
    "blocks",
    [
        pytest.param(None, id="no blocks"),
        pytest.param([table("a")], id="table of strings"),
        pytest.param(
            [paragraph(ast=[{"type": "strong", "content": [{"type": "code", "content": "x"}]}])], id="code in a line"
        ),
        pytest.param(
            [
                {
                    "type": "blockquote",
                    "id": "b0",
                    "blocks": [paragraph(ast=[{"type": "image", "src": "a", "alt": ""}])],
                }
            ],
            id="image in a quoted line",
        ),
    ],
)
async def test_a_document_of_a_structure_no_longer_read_is_refused(session, blocks):
    with pytest.raises(PydanticValidationError):
        StructuredDocument.model_validate({"blocks": blocks})
    document = await of_blocks(session, blocks)

    with pytest.raises(ValidationError, match="older version"):
        await spoken_texts(session, document.id)


@pytest.mark.parametrize(
    "blocks",
    [
        pytest.param([paragraph(html="Hi", plain_text="Hi", audio_block_idx=0)], id="before audio chunks"),
        pytest.param([table({"ast": []})], id="table"),
        pytest.param(
            [{"type": "code", "id": "b0", "content": "x"}, {"type": "image", "id": "b1", "src": "a", "alt": ""}],
            id="code and image blocks",
        ),
    ],
)
async def test_a_silent_document_is_not_taken_for_one_no_longer_read(session, blocks):
    assert StructuredDocument.model_validate({"blocks": blocks}).get_audio_blocks() == []
    document = await of_blocks(session, blocks)

    assert await spoken_texts(session, document.id) == {}


async def test_blocks_are_ordered_by_their_index_then_by_their_place(session):
    first = [{"text": "d", "audio_block_idx": 10}, {"text": "b", "audio_block_idx": 2}]
    second = [{"text": "a", "audio_block_idx": 1}, {"text": "c", "audio_block_idx": 2}]
    document = await of_blocks(session, [paragraph(audio_chunks=first), paragraph(audio_chunks=second)])

    assert await spoken_texts(session, document.id) == {0: "a", 1: "b", 2: "c", 3: "d"}


@contextmanager
def event_loop_holds(monkeypatch):
    """Collects the processor seconds of each step the event loop takes, which other work on the machine does not lengthen.

    A step that blocks without computing is not seen.
    """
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
    said = [f"Block {i} " + "is read aloud. " * 12 for i in range(WAR_AND_PEACE_BLOCKS)]

    def of(texts: list[str]) -> str:
        blocks = [
            ParagraphBlock(
                id=f"b{i}",
                ast=[TextContent(content=text)],
                audio_chunks=[AudioChunk(text=text, audio_block_idx=i, ast=[TextContent(content=text)])],
            )
            for i, text in enumerate(texts)
        ]
        return StructuredDocument(blocks=blocks).model_dump_json()

    async def longest_hold(copies: list[Document], block: int) -> float:
        """The lower of the copies' figures, since a play may meet something longer by chance."""
        longest = []
        for copy in copies:
            with event_loop_holds(monkeypatch) as holds:
                tab.play(copy.id, block)
                assert (await tab.hear())["status"] == "queued"
            longest.append(max(holds))
        return min(longest)

    content = of(said)
    assert len(content) > WAR_AND_PEACE_BYTES
    short_texts = [await stored(session, of(said[:5])) for _ in range(3)]
    books = [await stored(session, content) for _ in range(2)]
    await longest_hold(short_texts, 0)  # the first play also fills caches

    short = await longest_hold(short_texts, 1)
    long = max([await longest_hold(books, block) for block in (2, 9_000, WAR_AND_PEACE_BLOCKS - 1)])

    assert long < 3 * short, f"{long * 1000:.1f} ms against {short * 1000:.1f} ms"
    assert await spoken_texts(session, books[0].id) == dict(enumerate(said))
