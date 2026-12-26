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

from tests.deadline import NEVER_S
from yapit.gateway.api.v1 import documents
from yapit.gateway.auth import User, authenticate, authenticate_optional
from yapit.gateway.document import batch_poller
from yapit.gateway.document.batch_poller import BatchPoller
from yapit.gateway.document.processors.gemini import GeminiExtractor, create_gemini_config
from yapit.gateway.document.types import ExtractedPage
from yapit.gateway.domain_models import Document, SubscriptionStatus, UsageLog, UserSubscription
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
        self.batches: list[str] = []
        self.finished: dict[str, list[dict]] = {}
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
        self.batches.append(f"batches/{len(self.batches) + 1}")
        return self.job(self.batches[-1])

    async def get(self, name: str) -> types.BatchJob:
        assert name in self.batches
        self.polls += 1
        return self.job(name)

    async def download(self, file: str) -> bytes:
        results = self.finished.get(file.removeprefix("files/results/"), self.results)
        return "\n".join(json.dumps(line) if line else "" for line in results).encode()

    def job(self, name: str) -> types.BatchJob:
        return types.BatchJob(
            name=name,
            state=types.JobState("JOB_STATE_SUCCEEDED" if name in self.finished else self.state),
            dest=types.BatchJobDestination(file_name=f"files/results/{name}"),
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
        await asyncio.gather(*documents._extractions)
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


async def test_a_batch_of_an_image_is_refused(client, as_subscribed_user, gemini):
    upload = await client.post("/v1/documents/prepare/upload", files={"file": ("cat.png", b"a picture", "image/png")})
    assert upload.status_code == 200, upload.text

    body = {"hash": upload.json()["hash"], "ai_transform": True, "batch_mode": True}
    response = await client.post("/v1/documents/document", json=body)

    assert (response.status_code, response.json()["detail"]) == (422, "Batch mode takes PDFs only")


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


def sign_in_as(app, user_id: str) -> None:
    for dependency in (authenticate, authenticate_optional):
        app.dependency_overrides[dependency] = lambda: User(id=user_id, is_anonymous=False)


@pytest.fixture
async def second_reader(session, subscribed_user) -> str:
    subscription = subscribed_user["subscription"]
    session.add(
        UserSubscription(
            user_id="second-reader",
            plan_id=subscribed_user["plan"].id,
            status=SubscriptionStatus.active,
            current_period_start=subscription.current_period_start,
            current_period_end=subscription.current_period_end,
        )
    )
    await session.commit()
    return "second-reader"


async def test_two_readers_submitting_one_file_each_get_their_document_and_pay_for_their_own_batch(
    client, app, session, subscribed_user, second_reader, gemini, poller
):
    first, second = subscribed_user["user_id"], second_reader
    redis = app.state.redis_client
    prepared = await _upload(client, 2)

    sign_in_as(app, first)
    submitted = await submit(client, app, prepared)
    sign_in_as(app, second)
    await submit(client, app, prepared, pages=[1])

    async def seen_by(reader: str) -> dict:
        sign_in_as(app, reader)
        return await status(client, submitted)

    assert [((s := await seen_by(r))["status"], s["total_pages"]) for r in (first, second)] == [
        ("PENDING", 2),
        ("PENDING", 1),
    ]

    gemini.finished["batches/2"] = [page(1, "Read for the second.", TOKENS)]
    await poller.poll()
    assert (await seen_by(first))["status"] == "PENDING"
    assert await text(client, (await seen_by(second))["document_id"]) == "Read for the second."
    assert await get_reservation(redis, first, submitted["content_hash"]) is not None
    assert await get_reservation(redis, second, submitted["content_hash"]) is None

    gemini.finished["batches/1"] = [page(0, usage=TOKENS), page(1, "Read for the first.", TOKENS)]
    await poller.poll()
    await poller.poll()
    assert await text(client, (await seen_by(first))["document_id"]) == "Batch page 0.\n\nRead for the first."

    billed = (await session.exec(select(UsageLog))).all()
    a_page = 1000 + 6 * (200 + 50)
    assert sorted((b.user_id, b.details["batch_job"], b.details["page_idx"], b.amount) for b in billed) == [
        (second, "batches/2", 1, a_page),
        (first, "batches/1", 0, a_page),
        (first, "batches/1", 1, a_page),
    ]
    assert await get_reservation(redis, first, submitted["content_hash"]) is None


async def submitted_to_an_older_gateway(redis, reader: str, content_hash: str) -> None:
    # What the gateway wrote while it stored batches by the file alone (d0c9732)
    record = {
        "job_name": "batches/old",
        "user_id": reader,
        "content_hash": content_hash,
        "total_pages": 1,
        "submitted_at": "2026-12-26T12:00:00+00:00",
        "status": "PENDING",
        "title": "Book",
        "content_type": "application/pdf",
        "file_size": 1000,
        "pages_requested": [0],
        "pages_submitted": [0],
        "figure_urls_by_page": {},
        "is_public": False,
        "prompt_hash": None,
        "poll_count": 7,
        "document_id": None,
        "error": None,
    }
    await redis.set(f"batch:{content_hash}", json.dumps(record))
    await redis.sadd("active_batch_jobs", content_hash)


async def test_a_batch_an_older_gateway_submitted_still_becomes_its_readers_document(
    client, app, session, as_subscribed_user, second_reader, gemini, poller
):
    redis = app.state.redis_client
    prepared = await _upload(client, 2)
    reader, content_hash = as_subscribed_user.id, prepared.content_hash
    await submitted_to_an_older_gateway(redis, reader, content_hash)
    gemini.batches.append("batches/old")

    sign_in_as(app, second_reader)
    submitted = await submit(client, app, prepared, pages=[1])
    assert (await status(client, submitted))["status"] == "PENDING"
    sign_in_as(app, reader)
    assert (await status(client, submitted))["status"] == "PENDING"

    gemini.finished = {
        "batches/old": [page(0, "Read for the first.", TOKENS)],
        "batches/2": [page(1, "Read for the second.", TOKENS)],
    }
    await poller.poll()
    await poller.poll()

    assert gemini.polls == 2
    assert await text(client, (await status(client, submitted))["document_id"]) == "Read for the first."
    sign_in_as(app, second_reader)
    assert await text(client, (await status(client, submitted))["document_id"]) == "Read for the second."
    billed = (await session.exec(select(UsageLog))).all()
    assert {(b.user_id, b.details["batch_job"]) for b in billed} == {
        (reader, "batches/old"),
        (second_reader, "batches/2"),
    }
    assert len(billed) == 2

    sign_in_as(app, "someone-else")
    assert (await client.get(f"/v1/documents/batch/{content_hash}/status")).status_code == 404


async def test_submitting_a_file_again_replaces_the_readers_batch_from_an_older_gateway(
    client, app, session, as_subscribed_user, gemini, poller
):
    prepared = await _upload(client, 1)
    await submitted_to_an_older_gateway(app.state.redis_client, as_subscribed_user.id, prepared.content_hash)
    gemini.batches.append("batches/old")
    submitted = await submit(client, app, prepared)

    gemini.finish(page(0, usage=TOKENS))
    await poller.poll()
    await poller.poll()

    assert (await status(client, submitted))["status"] == "SUCCEEDED"
    [billed] = (await session.exec(select(UsageLog))).all()
    assert billed.details["batch_job"] == "batches/2"


async def test_two_gateways_that_see_one_batch_end_make_one_document_and_one_bill(
    client, app, session, as_subscribed_user, gemini, poller
):
    submitted = await submit(client, app)
    answer = gemini.aio.batches.get
    both_asked = asyncio.Barrier(2)

    async def answered_together(name):
        await both_asked.wait()
        return await answer(name)

    gemini.aio.batches.get = answered_together
    gemini.finish(*(page(idx, usage=TOKENS) for idx in range(3)))
    await asyncio.wait_for(asyncio.gather(poller.poll(), poller.poll()), NEVER_S)

    [document] = (await session.exec(select(Document))).all()
    billed = (await session.exec(select(UsageLog))).all()
    assert sorted(b.details["page_idx"] for b in billed) == [0, 1, 2]
    done = await status(client, submitted)
    assert (done["status"], done["document_id"]) == ("SUCCEEDED", str(document.id))
    assert await get_reservation(app.state.redis_client, as_subscribed_user.id, submitted["content_hash"]) is None


async def test_a_batch_stays_done_when_another_gateway_was_told_it_still_runs(
    client, app, as_subscribed_user, gemini, poller
):
    submitted = await submit(client, app)
    answer = gemini.aio.batches.get
    asked, ended = asyncio.Event(), asyncio.Event()

    async def runs_still(name):
        gemini.aio.batches.get = answer
        gemini.state = "JOB_STATE_RUNNING"
        running = await answer(name)
        asked.set()
        await ended.wait()
        return running

    gemini.aio.batches.get = runs_still
    late = asyncio.create_task(poller.poll())
    await asyncio.wait_for(asked.wait(), NEVER_S)
    gemini.finish(page(0))
    await poller.poll()
    done = await status(client, submitted)
    ended.set()
    await late

    assert done["status"] == "SUCCEEDED"
    assert await status(client, submitted) == done


@pytest.mark.parametrize("failure", ["first", "last"])
async def test_a_batch_one_gateway_made_a_document_of_is_done_though_another_could_not_read_it(
    client, app, session, as_subscribed_user, gemini, poller, failure
):
    submitted = await submit(client, app)
    gemini.finish(page(0, usage=TOKENS))
    answer, download = gemini.aio.batches.get, gemini.aio.files.download
    both_asked = asyncio.Barrier(2)

    async def answered_together(name):
        await both_asked.wait()
        return await answer(name)

    async def read_in_turn(file):
        reader = asyncio.current_task()
        await turn[reader].wait()
        if reader is fails:
            raise ConnectionError("no route")
        return await download(file)

    gemini.aio.batches.get, gemini.aio.files.download = answered_together, read_in_turn
    reads, fails = asyncio.create_task(poller.poll()), asyncio.create_task(poller.poll())
    turn = {reads: asyncio.Event(), fails: asyncio.Event()}
    for gateway in (fails, reads) if failure == "first" else (reads, fails):
        turn[gateway].set()
        await asyncio.wait_for(gateway, NEVER_S)

    [document] = (await session.exec(select(Document))).all()
    done = await status(client, submitted)
    assert (done["status"], done["error"], done["document_id"]) == ("SUCCEEDED", None, str(document.id))


@pytest.mark.parametrize("stopped", ["reading the results", "with the document stored"])
async def test_a_batch_whose_gateway_stopped_while_ending_it_is_ended_by_the_next(
    client, app, session, as_subscribed_user, gemini, poller, monkeypatch, stopped
):
    submitted = await submit(client, app)
    gemini.finish(page(0, usage=TOKENS))
    reached = asyncio.Event()

    async def never_returns(*args, **kwargs):
        reached.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as stuck:
        if stopped == "reading the results":
            stuck.setattr(gemini.aio.files, "download", never_returns)
        else:
            stuck.setattr(app.state.redis_client, "transaction", never_returns)
        await poller.start()
        await asyncio.wait_for(reached.wait(), NEVER_S)
        await poller.stop()
    assert (await status(client, submitted))["status"] == "PENDING"

    await poller.poll()

    [document] = (await session.exec(select(Document))).all()
    done = await status(client, submitted)
    assert (done["status"], done["document_id"]) == ("SUCCEEDED", str(document.id))
    assert len((await session.exec(select(UsageLog))).all()) == 1


async def test_a_gateway_that_gives_up_preparing_leaves_the_batch_submitted_again_alone(
    client, app, as_subscribed_user, gemini, poller
):
    upload = gemini.aio.files.upload
    uploading = asyncio.Event()

    async def stuck(file, config):
        uploading.set()
        await asyncio.Event().wait()

    gemini.aio.files.upload = stuck
    prepared = await _upload(client, 3)
    first = asyncio.create_task(submit(client, app, prepared))
    await asyncio.wait_for(uploading.wait(), NEVER_S)
    [given_up] = documents._extractions
    documents._extractions.discard(given_up)  # it is another gateway's

    gemini.aio.files.upload = upload
    submitted = await submit(client, app, prepared)
    given_up.cancel()
    await asyncio.gather(given_up, first, return_exceptions=True)

    assert (await status(client, submitted))["status"] == "PENDING"
    assert await get_reservation(app.state.redis_client, as_subscribed_user.id, submitted["content_hash"]) is not None
    gemini.finish(page(0))
    await poller.poll()
    assert (await status(client, submitted))["status"] == "SUCCEEDED"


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
    redis = app.state.redis_client
    [record] = await redis.keys("batch_job:*")
    await redis.delete(record)

    await poller.poll()

    assert gemini.polls == 0
    assert (await client.get(f"/v1/documents/batch/{submitted['content_hash']}/status")).status_code == 404


async def test_a_document_submitted_again_in_vain_is_asked_about_no_more(
    client, app, as_subscribed_user, gemini, poller
):
    prepared = await _upload(client, 3)
    await submit(client, app, prepared)

    async def refuse(file, config):
        await poller.poll()
        raise RuntimeError("no route")

    gemini.aio.files.upload = refuse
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
    await asyncio.wait_for(enough.wait(), NEVER_S)
    await poller.stop()

    assert gemini.polls == 2
    assert (waits[0], waits[2]) == (15, 15)
    assert waits[1] > 0
