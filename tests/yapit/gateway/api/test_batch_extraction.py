"""A document extracted as a batch: submitted to Gemini, asked after until it ends, billed, and made of the pages that
came back and those already extracted. Gemini and the YOLO worker are stood in for; Redis, the caches and the
database are real.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors
from google.genai import types
from sqlmodel import select

from yapit.gateway.api.v1 import documents
from yapit.gateway.auth import User, authenticate
from yapit.gateway.document import batch_poller
from yapit.gateway.document.batch_poller import BatchPoller
from yapit.gateway.document.processors.gemini import GeminiExtractor, create_gemini_config
from yapit.gateway.document.types import ExtractedPage
from yapit.gateway.domain_models import UsageLog
from yapit.gateway.reservations import get_reservation

from ..yolo_stand_in import figure, yolo_worker
from .test_ai_extraction_billing import _upload

CONFIG = create_gemini_config()


class Gemini:
    """The part of the Gemini SDK's client that batches go through."""

    def __init__(self) -> None:
        self.state = "JOB_STATE_PENDING"
        self.refusal: Exception | None = None
        self.uploaded: list[dict] = []
        self.results: list[dict | None] = []
        self.polls = 0
        self.aio = SimpleNamespace(
            files=SimpleNamespace(upload=self.upload, download=self.download),
            batches=SimpleNamespace(create=self.create, get=self.get),
        )

    async def upload(self, file: str, config) -> types.File:
        if self.refusal:
            raise self.refusal
        self.uploaded = [json.loads(line) for line in Path(file).read_text().splitlines()]
        return types.File(name="files/requests")

    async def create(self, model: str, src: str, config) -> types.BatchJob:
        assert src == "files/requests"
        return self.job()

    async def get(self, name: str) -> types.BatchJob:
        assert name == "batches/1"
        self.polls += 1
        return self.job()

    async def download(self, file: str) -> bytes:
        assert file == "files/results"
        return "\n".join(json.dumps(line) if line else "" for line in self.results).encode()

    def job(self) -> types.BatchJob:
        return types.BatchJob(
            name="batches/1",
            state=types.JobState(self.state),
            dest=types.BatchJobDestination(file_name="files/results"),
        )

    def finish(self, *results: dict | None) -> None:
        self.state = "JOB_STATE_SUCCEEDED"
        self.results = list(results)


def page(idx: int, text: str = "", usage: dict | None = None) -> dict:
    """One page's line in the results file, as Gemini writes it."""
    response = {"candidates": [{"content": {"parts": [{"text": text or f"Batch page {idx}."}]}}]}
    if usage:
        response["usageMetadata"] = usage
    return {"key": f"page_{idx}", "response": response}


TOKENS = {"promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 50}


@pytest.fixture
def gemini(app, tmp_path):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Extract this page.")
    stand_in = Gemini()
    extractor = GeminiExtractor(
        client=stand_in, redis=app.state.redis_client, image_storage=app.state.image_storage, prompt_path=prompt
    )
    app.state.ai_extractor_config, app.state.ai_extractor = CONFIG, extractor
    yield stand_in
    app.state.ai_extractor_config = app.state.ai_extractor = None


@pytest.fixture
def poller(app, gemini) -> BatchPoller:
    return BatchPoller(
        gemini_client=gemini,
        redis=app.state.redis_client,
        extraction_cache=app.state.extraction_cache,
        transformer=app.state.document_transformer,
        config=CONFIG,
    )


async def submit(client, app, prepared=None, figures=(), **request) -> dict:
    """Submit an upload as a batch and wait until it is with Gemini, or failed on the way."""
    prepared = prepared or await _upload(client, 3)
    body = {"hash": prepared.hash, "ai_transform": True, "batch_mode": True, **request}
    async with yolo_worker(app.state.redis_client, figures):
        response = await client.post("/v1/documents/document", json=body)
        assert response.status_code == 202, response.text
        await asyncio.gather(*documents._background_tasks)
    return response.json()


async def status(client, submitted: dict) -> dict:
    response = await client.get(f"/v1/documents/batch/{submitted['content_hash']}/status")
    assert response.status_code == 200, response.text
    return response.json()


async def text(client, document_id: str) -> str:
    return (await client.get(f"/v1/documents/{document_id}")).json()["original_text"]


async def test_a_batch_becomes_a_document_once_gemini_is_done(client, app, session, as_subscribed_user, gemini, poller):
    redis = app.state.redis_client
    submitted = await submit(client, app)

    assert submitted["total_pages"] == 3
    assert [line["key"] for line in gemini.uploaded] == ["page_0", "page_1", "page_2"]
    assert (await status(client, submitted))["status"] == "PENDING"
    assert await get_reservation(redis, as_subscribed_user.id, submitted["content_hash"]) is not None

    await poller.poll()
    assert (await status(client, submitted))["status"] == "PENDING"

    gemini.state = "JOB_STATE_RUNNING"
    await poller.poll()
    assert (await status(client, submitted))["status"] == "RUNNING"

    gemini.finish(page(1, usage=TOKENS), None, page(0), page(2, usage={}))
    await poller.poll()
    await poller.poll()

    done = await status(client, submitted)
    assert (done["status"], done["error"], gemini.polls) == ("SUCCEEDED", None, 3)
    assert await text(client, done["document_id"]) == "Batch page 0.\n\nBatch page 1.\n\nBatch page 2."
    assert await get_reservation(redis, as_subscribed_user.id, submitted["content_hash"]) is None
    [billed] = (await session.exec(select(UsageLog).where(UsageLog.user_id == as_subscribed_user.id))).all()
    # Gemini's output costs six times its input
    assert (billed.amount, billed.details["page_idx"]) == (1000 + 6 * (200 + 50), 1)


async def test_figures_found_on_a_page_are_asked_for_and_put_in_its_text(
    client, app, as_subscribed_user, gemini, poller
):
    figures = (figure(row="row0", width_pct=45), figure(width_pct=0))
    submitted = await submit(client, app, await _upload(client, 1), figures)
    [request] = gemini.uploaded
    assert "This page contains 2 figure(s)" in request["request"]["contents"][1]["parts"][0]["text"]

    gemini.finish(page(0, "Intro.\n\n![A cat](detected-image)"))
    await poller.poll()

    content = submitted["content_hash"]
    written = await text(client, (await status(client, submitted))["document_id"])
    assert written == f"Intro.\n\n![A cat](/images/{content}/0_0.png?w=45.0&row=row0)\n\n![](/images/{content}/0_1.png)"


async def test_only_pages_not_extracted_before_are_submitted(client, app, as_subscribed_user, gemini, poller):
    prepared = await _upload(client, 3)
    await cache(app, prepared.content_hash, 0, 2)

    submitted = await submit(client, app, prepared)
    assert [line["key"] for line in gemini.uploaded] == ["page_1"]
    assert submitted["total_pages"] == 3
    assert (await status(client, submitted))["total_pages"] == 3

    gemini.finish(page(1))
    await poller.poll()

    written = await text(client, (await status(client, submitted))["document_id"])
    assert written == "Cached page 0.\n\nBatch page 1.\n\nCached page 2."


async def test_a_batch_of_pages_all_extracted_before_is_a_document_at_once(client, app, as_subscribed_user, gemini):
    prepared = await _upload(client, 3)
    await cache(app, prepared.content_hash, 0, 2)

    submitted = await submit(client, app, prepared, pages=[0, 2])

    done = await status(client, submitted)
    assert (done["status"], done["total_pages"]) == ("SUCCEEDED", 2)
    assert await text(client, done["document_id"]) == "Cached page 0.\n\nCached page 2."
    assert gemini.uploaded == []


async def cache(app, content_hash: str, *pages: int, prompt_hash: str | None = None) -> None:
    for idx in pages:
        await app.state.extraction_cache.store(
            CONFIG.extraction_cache_key(content_hash, idx, prompt_hash),
            ExtractedPage(markdown=f"Cached page {idx}.", images=[]).model_dump_json().encode(),
        )


async def test_pages_gemini_or_the_cache_lost_are_left_out(client, app, as_subscribed_user, gemini, poller):
    prepared = await _upload(client, 3)
    await cache(app, prepared.content_hash, 0)
    submitted = await submit(client, app, prepared)
    await app.state.extraction_cache.delete(CONFIG.extraction_cache_key(prepared.content_hash, 0, None))

    gemini.finish({"key": "page_1", "error": {"code": 13}}, page(2), {"response": page(0)["response"]})
    await poller.poll()

    assert await text(client, (await status(client, submitted))["document_id"]) == "Batch page 2."


@pytest.mark.parametrize("state", ["FAILED", "EXPIRED"])
async def test_a_batch_gemini_gives_up_on_says_so_and_frees_the_readers_balance(
    client, app, as_subscribed_user, gemini, poller, state
):
    submitted = await submit(client, app)
    gemini.state = f"JOB_STATE_{state}"

    await poller.poll()
    await poller.poll()

    ended = await status(client, submitted)
    assert (ended["status"], ended["document_id"]) == (state, None)
    assert ended["error"] == f"Job ended with status: {state}"
    assert await get_reservation(app.state.redis_client, as_subscribed_user.id, submitted["content_hash"]) is None
    assert gemini.polls == 1


@pytest.mark.parametrize(
    ("refusal", "message"),
    [
        (RuntimeError("no route"), "Batch preparation failed. Please try again."),
        (
            genai_errors.ClientError(402, {"error": {"message": "credits depleted"}}),
            documents.AI_OUT_OF_CREDIT_MESSAGE,
        ),
    ],
    ids=["unreachable", "out of credit"],
)
async def test_a_batch_gemini_does_not_take_says_so_and_frees_the_readers_balance(
    client, app, as_subscribed_user, gemini, refusal, message
):
    gemini.refusal = refusal

    submitted = await submit(client, app)

    failed = await status(client, submitted)
    assert (failed["status"], failed["error"]) == ("FAILED", message)
    assert await get_reservation(app.state.redis_client, as_subscribed_user.id, submitted["content_hash"]) is None


async def test_a_batch_whose_record_expired_while_it_was_prepared_is_not_brought_back(
    client, app, as_subscribed_user, gemini
):
    async def expire(file, config):
        await app.state.redis_client.flushdb()
        raise RuntimeError("no route")

    gemini.aio.files.upload = expire
    submitted = await submit(client, app)

    response = await client.get(f"/v1/documents/batch/{submitted['content_hash']}/status")
    assert response.status_code == 404


async def test_a_batch_is_shown_to_who_submitted_it_only(client, app, as_subscribed_user, gemini):
    submitted = await submit(client, app)
    app.dependency_overrides[authenticate] = lambda: User(id="someone-else", is_anonymous=False)

    response = await client.get(f"/v1/documents/batch/{submitted['content_hash']}/status")

    assert response.status_code == 404


async def test_a_batch_gemini_could_not_be_asked_about_is_asked_about_again(
    client, app, as_subscribed_user, gemini, poller
):
    submitted = await submit(client, app)
    answer = gemini.aio.batches.get

    async def unreachable(name):
        raise ConnectionError

    gemini.aio.batches.get = unreachable
    await poller.poll()
    assert (await status(client, submitted))["status"] == "PENDING"

    gemini.aio.batches.get = answer
    gemini.finish(page(0))
    await poller.poll()
    assert (await status(client, submitted))["status"] == "SUCCEEDED"


async def test_a_batch_whose_record_expired_is_asked_about_no_more(client, app, as_subscribed_user, gemini, poller):
    submitted = await submit(client, app)
    await app.state.redis_client.delete(f"batch:{submitted['content_hash']}")

    await poller.poll()

    assert gemini.polls == 0
    assert await app.state.redis_client.smembers("active_batch_jobs") == set()


async def test_a_document_submitted_again_in_vain_is_asked_about_no_more(
    client, app, as_subscribed_user, gemini, poller
):
    prepared = await _upload(client, 3)
    await submit(client, app, prepared)
    gemini.refusal = RuntimeError("no route")
    submitted = await submit(client, app, prepared)

    await poller.poll()

    assert gemini.polls == 0
    assert (await status(client, submitted))["status"] == "FAILED"


async def test_pages_read_under_the_readers_own_prompt_are_kept_apart_from_the_servers(
    client, app, as_subscribed_user, gemini, poller
):
    prepared = await _upload(client, 2)
    own = {"extraction_prompt": "Only the headings."}
    submitted = await submit(client, app, prepared, pages=[0], **own)
    gemini.finish(page(0, "Heading."))
    await poller.poll()

    gemini.state = "JOB_STATE_PENDING"
    submitted = await submit(client, app, prepared, **own)
    assert [line["key"] for line in gemini.uploaded] == ["page_1"]
    gemini.finish(page(1, "Another heading."))
    await poller.poll()
    assert await text(client, (await status(client, submitted))["document_id"]) == "Heading.\n\nAnother heading."

    gemini.state = "JOB_STATE_PENDING"
    await submit(client, app, prepared)
    assert [line["key"] for line in gemini.uploaded] == ["page_0", "page_1"]


async def test_a_batch_cancelled_at_gemini_says_it_failed_and_frees_the_readers_balance(
    client, app, as_subscribed_user, gemini, poller
):
    submitted = await submit(client, app)
    gemini.state = "JOB_STATE_CANCELLED"

    await poller.poll()

    ended = await status(client, submitted)
    assert (ended["status"], ended["error"]) == ("FAILED", "Job ended with status: FAILED")
    assert await get_reservation(app.state.redis_client, as_subscribed_user.id, submitted["content_hash"]) is None


async def test_a_batch_that_brought_no_page_back_says_it_failed(client, app, as_subscribed_user, gemini, poller):
    submitted = await submit(client, app)
    gemini.finish({"key": "page_0", "error": {"code": 13}}, {"key": "page_1", "status": "gone"}, {"key": "page_2"})

    await poller.poll()

    ended = await status(client, submitted)
    assert (ended["status"], ended["document_id"]) == ("FAILED", None)
    assert ended["error"] == "No page could be extracted. Please try again."


async def test_a_batch_whose_results_cannot_be_read_says_it_failed(client, app, as_subscribed_user, gemini, poller):
    submitted = await submit(client, app)
    gemini.finish(page(0))

    async def unreachable(file):
        raise ConnectionError("no route")

    gemini.aio.files.download = unreachable
    await poller.poll()

    ended = await status(client, submitted)
    assert (ended["status"], ended["document_id"]) == ("FAILED", None)
    assert ended["error"] == "Reading the results failed. Please try again."
    assert await get_reservation(app.state.redis_client, as_subscribed_user.id, submitted["content_hash"]) is None


async def test_the_poller_asks_every_fifteen_seconds_and_through_an_outage(
    client, app, as_subscribed_user, gemini, poller, monkeypatch
):
    await submit(client, app)
    waits: list[float] = []
    enough = asyncio.Event()
    smembers = app.state.redis_client.smembers

    async def is_down(_key: str) -> set[bytes]:
        raise ConnectionError("redis is down")

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        monkeypatch.setattr(app.state.redis_client, "smembers", is_down if len(waits) == 1 else smembers)
        if len(waits) == 3:
            enough.set()
            await asyncio.Event().wait()

    stood_in = SimpleNamespace(sleep=sleep, create_task=asyncio.create_task, wait=asyncio.wait)
    monkeypatch.setattr(batch_poller, "asyncio", stood_in)
    monkeypatch.setattr("yapit.gateway.backoff.asyncio", stood_in)

    await poller.start()
    await asyncio.wait_for(enough.wait(), 5)
    await poller.stop()

    assert gemini.polls == 2
    assert (waits[0], waits[2]) == (15, 15)
    assert waits[1] > 0
