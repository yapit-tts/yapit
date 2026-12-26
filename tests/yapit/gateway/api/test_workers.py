"""The Kokoro and YOLO workers as their containers start them, with a stand-in for each model.

torch and the model packages are only in the workers' images, so `images` puts stand-ins under their names.
"""

import asyncio
import base64
import contextlib
import io
import json
import runpy
import sys
import time
import uuid
from types import ModuleType, SimpleNamespace
from typing import ClassVar

import av
import numpy as np
import pymupdf
import pytest
from PIL import Image

from yapit.contracts import (
    TTS_JOBS,
    TTS_RESULTS,
    YOLO_JOBS,
    YOLO_QUEUE,
    YOLO_RESULT,
    SynthesisJob,
    SynthesisParameters,
    WorkerResult,
    YoloJob,
    YoloResult,
    get_queue_name,
)
from yapit.queue import QueueConfig, push_job
from yapit.workers.kokoro.ogg_opus import KOKORO_SAMPLE_RATE

KOKORO_QUEUE = QueueConfig(queue_name=get_queue_name("kokoro"), jobs_key=TTS_JOBS)
PAGE_QUEUE = QueueConfig(queue_name=YOLO_QUEUE, jobs_key=YOLO_JOBS)


@pytest.fixture
def images(monkeypatch, _test_settings):
    """Install stand-in packages, and drop the worker modules that imported them once the test is over."""
    monkeypatch.setenv("REDIS_URL", _test_settings.redis_url)
    monkeypatch.setenv("WORKER_ID", "worker-1")
    monkeypatch.setenv("DEVICE", "cpu")
    workers = ("yapit.workers.kokoro.adapter", "yapit.workers.yolo.__main__")

    def forget() -> None:
        for name in workers:
            sys.modules.pop(name, None)

    def install(**modules: dict) -> None:
        for name, contents in {"torch": {"cuda": SimpleNamespace(is_available=lambda: False)}, **modules}.items():
            module = ModuleType(name)
            vars(module).update(contents)
            monkeypatch.setitem(sys.modules, name, module)

    forget()
    yield install
    forget()


@contextlib.asynccontextmanager
async def worker_container(module: str):
    """`python -m module`, on a thread of its own; the caller has to have it end with SystemExit."""

    def run() -> None:
        with contextlib.suppress(SystemExit):
            runpy.run_module(module, run_name="__main__")

    container = asyncio.create_task(asyncio.to_thread(run))
    yield
    await asyncio.wait_for(container, timeout=10)


async def answer_to(redis, key: str) -> bytes:
    answer = await redis.brpop(key, timeout=10)
    assert answer is not None, f"nothing arrived on {key}"
    return answer[1]


# Kokoro


class KokoroPipeline:
    """Speaks each sentence as one second of audio, with the times of its words from the sentence's own start."""

    loaded: ClassVar[list[tuple[str, str]]] = []

    def __init__(self, repo_id: str, lang_code: str, model):
        self.lang_code = lang_code

    def load_voice(self, voice: str) -> None:
        self.loaded.append((self.lang_code, voice))

    def __call__(self, text: str, voice: str, speed: float, split_pattern: str):
        if text == "stop the worker":
            raise SystemExit
        assert (self.lang_code, voice) in self.loaded
        silence = SimpleNamespace(audio=None, tokens=None)
        if text == "(nothing to say)":
            yield silence
            return
        for sentence in text.split(". "):
            spoken = np.full(KOKORO_SAMPLE_RATE, 0.1, dtype=np.float32)
            words = [SimpleNamespace(text=sentence, start_ts=0.25, end_ts=0.75)]
            if sentence == "...":
                yield silence
                yield SimpleNamespace(audio=SimpleNamespace(numpy=lambda pcm=spoken: pcm), tokens=None)
            else:
                unplaced = SimpleNamespace(text=",", start_ts=None, end_ts=None)
                yield SimpleNamespace(audio=SimpleNamespace(numpy=lambda pcm=spoken: pcm), tokens=[*words, unplaced])


@pytest.fixture
def kokoro_image(images, monkeypatch):
    monkeypatch.setattr(KokoroPipeline, "loaded", [])
    model = SimpleNamespace(to=lambda device: SimpleNamespace(eval=lambda: "the model"))
    images(kokoro={"KModel": lambda repo_id: model, "KPipeline": KokoroPipeline})


async def say(redis, text: str, voice: str = "af_heart") -> None:
    job = SynthesisJob(
        job_id=uuid.uuid4(),
        variant_hash=text,
        user_id="reader",
        document_id=uuid.uuid4(),
        block_idx=0,
        model_slug="kokoro",
        voice_slug=voice,
        usage_multiplier=1.0,
        synthesis_parameters=SynthesisParameters(
            model="kokoro", voice=voice, text=text, kwargs={"voice": voice, "speed": 1.0}
        ),
    )
    await push_job(redis, KOKORO_QUEUE, str(job.job_id), job.model_dump_json().encode(), score=time.time())


async def spoken(redis) -> WorkerResult:
    return WorkerResult.model_validate_json(await answer_to(redis, TTS_RESULTS))


async def test_the_kokoro_worker_speaks_blocks_in_the_voices_language(app, kokoro_image):
    redis = app.state.redis_client
    await redis.zadd(KOKORO_QUEUE.queue_name, {"evicted-while-it-was-queued": 0})

    async with worker_container("yapit.workers.kokoro"):
        await say(redis, "One. Two")
        english = await spoken(redis)
        await say(redis, "Uno", voice="ef_dora")
        spanish = await spoken(redis)
        await say(redis, "...")
        without_words = await spoken(redis)
        await say(redis, "(nothing to say)")
        nothing = await spoken(redis)
        await say(redis, "Hallo", voice="xx_nobody")
        unknown = await spoken(redis)
        await say(redis, "stop the worker")

    assert (english.variant_hash, english.duration_ms, english.worker_id) == ("One. Two", 2000, "worker-1")
    assert json.loads(english.word_timestamps_json or "") == [
        {"t": "One", "s": 0.25, "e": 0.75},
        {"t": "Two", "s": 1.25, "e": 1.75},
    ]
    with av.open(io.BytesIO(base64.b64decode(english.audio_base64 or ""))) as audio:
        assert audio.duration == pytest.approx(2_000_000, rel=0.02)
    assert (spanish.duration_ms, spanish.error) == (1000, None)
    assert (without_words.duration_ms, without_words.word_timestamps_json) == (1000, None)
    assert (nothing.audio_base64, nothing.duration_ms, nothing.error) == ("", 0, None)
    assert (unknown.audio_base64, unknown.error) == (None, "Synthesis failed")
    assert "xx_nobody"[0] in (unknown.error_detail or "")


@pytest.mark.parametrize("device, refusal", [("", ValueError), ("cuda", RuntimeError)])
def test_the_kokoro_worker_does_not_start_without_the_device_it_is_to_use(kokoro_image, monkeypatch, device, refusal):
    monkeypatch.setenv("DEVICE", device)

    with pytest.raises(refusal):
        runpy.run_module("yapit.workers.kokoro", run_name="__main__")


# YOLO

PAGE = (400, 800)  # points


class YoloModel:
    """Finds on every page what a test says is there: (class, left, top, right, bottom, confidence), 0-1 of the page."""

    found: ClassVar[list[tuple[str, float, float, float, float, float]]] = []

    def __init__(self, path: str):
        assert path == "weights.pt"

    def predict(self, image: Image.Image, **_options):
        names = {0: "title", 1: "figure"}
        if not self.found:
            boxes = np.zeros((0, 4))
        else:
            boxes = np.array([box for _, *box, _ in self.found]) * np.array([*image.size, *image.size])
        return [
            SimpleNamespace(
                names=names,
                boxes=SimpleNamespace(
                    cls=np.array([1 if kind == "figure" else 0 for kind, *_ in self.found]),
                    xyxy=boxes,
                    conf=np.array([confidence for *_, confidence in self.found]),
                ),
            )
        ]


def most_confident_first(boxes, scores, _iou_threshold):
    """Non-maximum suppression where no two boxes overlap enough to suppress one."""
    return np.argsort(-scores)


@pytest.fixture
def yolo_image(images, monkeypatch):
    monkeypatch.setattr(YoloModel, "found", [])
    ops = SimpleNamespace(nms=most_confident_first)
    images(
        torchvision={"ops": ops},
        **{"torchvision.ops": {}},
        doclayout_yolo={"YOLOv10": YoloModel},
        huggingface_hub={"hf_hub_download": lambda repo_id, filename: "weights.pt"},
    )


def page_with_a_red_box(left: float, top: float, right: float, bottom: float) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        box = pymupdf.Rect(left * PAGE[0], top * PAGE[1], right * PAGE[0], bottom * PAGE[1])
        page.draw_rect(box, color=None, fill=(1, 0, 0))
        return doc.tobytes()


async def look_at(redis, page: bytes) -> YoloResult:
    job_id = await send_page(redis, page)
    return YoloResult.model_validate_json(await answer_to(redis, YOLO_RESULT.format(job_id=job_id)))


async def send_page(redis, page: bytes) -> uuid.UUID:
    job = YoloJob(job_id=uuid.uuid4(), page_pdf_base64=base64.b64encode(page).decode())
    await push_job(redis, PAGE_QUEUE, str(job.job_id), job.model_dump_json().encode(), score=time.time())
    return job.job_id


@contextlib.asynccontextmanager
async def yolo_worker(app, _test_settings):
    from yapit.workers.yolo.__main__ import load_model, run_worker

    load_model()
    worker = asyncio.create_task(run_worker(_test_settings.redis_url, "worker-1"))
    yield app.state.redis_client
    worker.cancel()
    await asyncio.wait_for(worker, timeout=10)


async def test_the_yolo_worker_cuts_out_the_figures_of_a_page(app, yolo_image, monkeypatch):
    redis = app.state.redis_client
    monkeypatch.setattr(YoloModel, "found", [("title", 0, 0, 1, 0.1, 0.9), ("figure", 0.25, 0.5, 0.75, 0.75, 0.8)])
    await redis.zadd(YOLO_QUEUE, {"evicted-while-it-was-queued": 0})

    async with worker_container("yapit.workers.yolo"):
        result = await look_at(redis, page_with_a_red_box(0.25, 0.5, 0.75, 0.75))
        broken = await look_at(redis, b"not a page")

        def stop(*_args, **_options):
            raise SystemExit

        monkeypatch.setattr(YoloModel, "predict", stop)
        await send_page(redis, page_with_a_red_box(0, 0, 1, 1))

    [figure] = result.figures
    assert figure.bbox == pytest.approx((0.25, 0.5, 0.75, 0.75), abs=0.01)
    assert (figure.width_pct, figure.confidence, figure.row_group) == (50, 0.8, None)
    assert (result.page_width, result.page_height) == pytest.approx((400 / 72 * 300, 800 / 72 * 300), abs=1)
    crop = Image.open(io.BytesIO(base64.b64decode(figure.cropped_image_base64))).convert("RGB")
    assert crop.getpixel((crop.width // 2, crop.height // 2)) == (255, 0, 0)
    assert crop.width == pytest.approx(result.page_width / 2, abs=2)
    assert broken.figures == [] and broken.error


@pytest.mark.parametrize(
    "found, shown",
    [
        ([("title", 0, 0, 1, 0.1, 0.9)], []),
        # A figure almost inside another is dropped, whichever the model is surer of
        ([("figure", 0, 0, 1, 0.5, 0.9), ("figure", 0.1, 0.1, 0.5, 0.4, 0.5)], [(0, 0, None)]),
        ([("figure", 0, 0, 1, 0.5, 0.5), ("figure", 0.1, 0.1, 0.5, 0.4, 0.9)], [(0, 0, None)]),
        (
            [
                ("figure", 0.1, 0.1, 0.5, 0.4, 0.9),
                ("figure", 0, 0, 1, 0.5, 0.8),
                ("figure", 0.6, 0.1, 0.9, 0.4, 0.7),
            ],
            [(0, 0, None)],
        ),
        (
            [
                ("figure", 0, 0, 1, 0.3, 0.9),
                ("figure", 0, 0.5, 1, 0.9, 0.8),
                ("figure", 0.1, 0.1, 0.5, 0.2, 0.7),
            ],
            [(0, 0, None), (0, 0.5, None)],
        ),
        # Overlapping a little, both stay
        ([("figure", 0, 0, 1, 0.5, 0.9), ("figure", 0, 0.4, 1, 0.9, 0.5)], [(0, 0, None), (0, 0.4, None)]),
        # Read row by row and left to right; figures side by side share a row, one alone has none
        (
            [
                ("figure", 0.6, 0.6, 0.9, 0.8, 0.9),
                ("figure", 0.1, 0.6, 0.4, 0.8, 0.8),
                ("figure", 0.1, 0.1, 0.9, 0.3, 0.7),
            ],
            [(0.1, 0.1, None), (0.1, 0.6, "row0"), (0.6, 0.6, "row0")],
        ),
        (
            [
                ("figure", 0.1, 0.1, 0.4, 0.3, 0.9),
                ("figure", 0.1, 0.32, 0.4, 0.4, 0.8),
                ("figure", 0.5, 0.15, 0.9, 0.9, 0.7),
            ],
            [(0.1, 0.1, "row0"), (0.1, 0.32, None), (0.5, 0.15, "row0")],
        ),
    ],
    ids=[
        "none",
        "nested, less sure",
        "nested, surer",
        "one figure around two",
        "one of two figures with another in it",
        "touching",
        "rows",
        "a tall figure beside two",
    ],
)
async def test_the_figures_of_a_page_come_in_reading_order(app, _test_settings, yolo_image, monkeypatch, found, shown):
    monkeypatch.setattr(YoloModel, "found", found)

    async with yolo_worker(app, _test_settings) as redis:
        result = await look_at(redis, page_with_a_red_box(0, 0, 1, 1))

    assert result.error is None
    assert [(round(f.bbox[0], 2), round(f.bbox[1], 2), f.row_group) for f in result.figures] == shown


def test_the_yolo_worker_does_not_start_without_the_gpu_it_is_to_use(yolo_image, monkeypatch):
    monkeypatch.setenv("DEVICE", "cuda")

    with pytest.raises(RuntimeError):
        runpy.run_module("yapit.workers.yolo", run_name="__main__")
