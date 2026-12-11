"""Integration tests for TTS eviction (cursor_moved) behavior.

The server does not answer cursor_moved, so each test observes it through Redis. The socket handles
messages in order: once a synthesize sent after cursor_moved is answered, the eviction has run.
"""

import json
import uuid

import pytest
import redis.asyncio as aioredis

from yapit.contracts import TTS_JOBS, SynthesisJob, get_queue_name

BARRIER_BLOCK = 29


@pytest.fixture
async def redis_client():
    client = aioredis.from_url("redis://localhost:6379")
    yield client
    await client.aclose()


@pytest.fixture
async def multi_block_document(subscribed_client):
    """Create a document with multiple blocks for eviction testing."""
    # Each paragraph becomes a separate block - unique ID prevents cache hits from previous runs
    unique_id = uuid.uuid4().hex[:8]
    paragraphs = [f"Test paragraph {unique_id} number {i}. It has enough words to be a block." for i in range(30)]
    content = "\n\n".join(paragraphs)

    response = await subscribed_client.post(
        "/v1/documents/text",
        json={"content": content},
    )
    assert response.status_code == 201
    doc = response.json()

    blocks_response = await subscribed_client.get(f"/v1/documents/{doc['id']}/blocks")
    assert blocks_response.status_code == 200
    doc["blocks"] = blocks_response.json()

    assert len(doc["blocks"]) >= 30, f"Expected at least 30 blocks, got {len(doc['blocks'])}"
    return doc


async def queued_blocks(redis, document_id: str) -> list[int]:
    """The document's blocks waiting in the kokoro queue, in the order workers pull them."""
    job_ids = await redis.zrange(get_queue_name("kokoro"), 0, -1)
    blocks = []
    for job_id in job_ids:
        wrapper = await redis.hget(TTS_JOBS, job_id)
        if wrapper is None:
            continue
        job = SynthesisJob.model_validate_json(json.loads(wrapper)["job"])
        if str(job.document_id) == document_id:
            blocks.append(job.block_idx)
    return blocks


async def request_blocks_0_to_7(ws_client, document_id: str) -> None:
    await ws_client.synthesize(document_id=document_id, block_indices=list(range(8)))
    assert await ws_client.wait_for_any_status(7, timeout=10.0), "the request for blocks 0-7 was not answered"


async def move_cursor(ws_client, document_id: str, cursor: int) -> None:
    """Move the cursor and return once the server has evicted."""
    await ws_client.cursor_moved(document_id, cursor=cursor)
    await ws_client.synthesize(document_id=document_id, block_indices=[BARRIER_BLOCK])
    assert await ws_client.wait_for_any_status(BARRIER_BLOCK, timeout=10.0), "the barrier request was not answered"


@pytest.mark.asyncio
async def test_cursor_moved_takes_every_pending_block_off_the_queue(
    subscribed_ws_client, multi_block_document, redis_client
):
    """Even blocks at and past the cursor leave: the frontend re-requests what it needs."""
    document_id = multi_block_document["id"]
    await request_blocks_0_to_7(subscribed_ws_client, document_id)
    assert await queued_blocks(redis_client, document_id), "every block was pulled before the cursor moved"

    await move_cursor(subscribed_ws_client, document_id, cursor=5)

    assert set(await queued_blocks(redis_client, document_id)) <= {BARRIER_BLOCK}


@pytest.mark.asyncio
async def test_evicted_blocks_never_become_cached(subscribed_ws_client, multi_block_document, redis_client):
    document_id = multi_block_document["id"]
    await request_blocks_0_to_7(subscribed_ws_client, document_id)

    # A worker may pull the head of the queue before the eviction runs; the jobs behind it cannot be reached
    queued = await queued_blocks(redis_client, document_id)
    evicted = set(queued[1:])
    assert evicted, "every block was pulled before the cursor moved; nothing left to evict"
    await move_cursor(subscribed_ws_client, document_id, cursor=25)

    # Workers pull in queue order, so the barrier block's audio comes after any job left in the queue
    assert await subscribed_ws_client.wait_for_status(BARRIER_BLOCK, "cached", timeout=60.0)
    cached = {msg["block_idx"] for msg in subscribed_ws_client.get_status_messages() if msg["status"] == "cached"}
    assert not evicted & cached, f"Evicted blocks {evicted & cached} were still synthesized"
