"""Stands in for the YOLO worker: takes detection jobs off Redis and answers each with the figures given."""

import asyncio
import base64
from contextlib import asynccontextmanager

from redis.asyncio import Redis

from yapit.contracts import YOLO_JOBS, YOLO_QUEUE, YOLO_RESULT, DetectedFigure, YoloJob, YoloResult
from yapit.queue import QueueConfig, pull_job

QUEUE = QueueConfig(queue_name=YOLO_QUEUE, jobs_key=YOLO_JOBS)


def figure(image: bytes = b"png", bbox=(0.1, 0.1, 0.9, 0.3), width_pct: float = 80, row: str | None = None):
    return DetectedFigure(
        bbox=bbox,
        confidence=0.9,
        width_pct=width_pct,
        row_group=row,
        cropped_image_base64=base64.b64encode(image).decode(),
    )


@asynccontextmanager
async def yolo_worker(redis: Redis, figures: tuple[DetectedFigure, ...] = (), error: str | None = None):
    async def work() -> None:
        while True:
            if pulled := await pull_job(redis, QUEUE):
                job = YoloJob.model_validate_json(pulled.raw_job)
                result = YoloResult(
                    job_id=job.job_id,
                    figures=list(figures),
                    page_width=612,
                    page_height=792,
                    worker_id="stand-in",
                    processing_time_ms=1,
                    error=error,
                )
                await redis.lpush(YOLO_RESULT.format(job_id=job.job_id), result.model_dump_json())

    task = asyncio.create_task(work())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.wait([task])
