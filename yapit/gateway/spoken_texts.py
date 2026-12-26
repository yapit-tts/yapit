from uuid import UUID

from sqlalchemy.orm import defer
from sqlmodel import text
from sqlmodel.ext.asyncio.session import AsyncSession

from yapit.gateway.domain_models import Document
from yapit.gateway.exceptions import ValidationError

# Options that load a document without its text, megabytes for a book.
WITHOUT_CONTENT = [
    defer(Document.original_text, raiseload=True),  # ty: ignore[invalid-argument-type]
    defer(Document.structured_content, raiseload=True),  # ty: ignore[invalid-argument-type]
]

# `current` is false for a document StructuredDocument refuses: one of the older versions, whose table cells
# were strings, or whose code and images in a line of text had the types that blocks, which have an id, have now.
_SPOKEN_TEXTS = text("""
    WITH document_json AS MATERIALIZED (
        SELECT CAST(structured_content AS jsonb) AS content FROM document WHERE id = :document_id
    ),
    checked AS (
        SELECT content, COALESCE(jsonb_typeof(content -> 'blocks') = 'array', false)
            AND NOT jsonb_path_exists(content, '$.blocks.** ? (
                @.type == "table" && @.headers[*].type() == "string"
                || (@.type == "code" || @.type == "image") && !exists(@.id)
            )') AS current
        FROM document_json
    ),
    spoken AS (
        SELECT
            row_number() OVER (ORDER BY CAST(chunk ->> 'audio_block_idx' AS int), place) - 1 AS idx,
            chunk ->> 'text' AS said
        FROM checked, jsonb_path_query(content, 'strict $.blocks.**.audio_chunks[*]', silent => true)
            WITH ORDINALITY AS chunks (chunk, place)
        WHERE current
    )
    SELECT current, idx, said
    FROM checked
    LEFT JOIN spoken ON CAST(:blocks AS int[]) IS NULL OR idx = ANY(CAST(:blocks AS int[]))
    ORDER BY idx
""")


async def spoken_texts(db: AsyncSession, document_id: UUID, blocks: list[int] | None = None) -> dict[int, str]:
    """What a document's audio blocks say, by block index and in its order.

    `blocks` picks some of them; those the document does not have are left out.

    Postgres reads the document: a book's takes long enough to parse that here it would hold up every other request.
    """
    connection = await db.connection()
    rows = (await connection.execute(_SPOKEN_TEXTS, {"document_id": document_id, "blocks": blocks})).all()
    if any(not row.current for row in rows):
        raise ValidationError(
            "This document was created with an older version and is no longer compatible. Please re-upload it."
        )
    return {row.idx: row.said for row in rows if row.idx is not None}
