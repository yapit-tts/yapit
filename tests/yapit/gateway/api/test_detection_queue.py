"""The gateway's side of YOLO figure detection, against a real Redis."""

import uuid
from pathlib import Path
from types import SimpleNamespace

from yapit.contracts import YOLO_RESULT, YoloResult
from yapit.gateway.document.figures import prepare_page
from yapit.gateway.document.yolo_client import wait_for_result
from yapit.gateway.storage import LocalImageStorage

from ..yolo_stand_in import yolo_worker

PDF = Path("tests/fixtures/documents/multipage.pdf").read_bytes()


async def test_a_detection_records_how_long_its_job_waited_in_the_queue(app, metrics_events):
    redis = app.state.redis_client
    job_id = uuid.uuid4()
    result = YoloResult(
        job_id=job_id,
        figures=[],
        page_width=100,
        page_height=100,
        worker_id="yolo-1",
        processing_time_ms=40,
        queue_wait_ms=2500,
    )
    await redis.lpush(YOLO_RESULT.format(job_id=job_id), result.model_dump_json())

    await wait_for_result(redis, str(job_id))

    [complete] = [e for e in metrics_events() if e["event_type"] == "detection_complete"]
    assert complete["queue_wait_ms"] == 2500


async def test_a_page_the_worker_failed_on_goes_on_without_figures(app, tmp_path, metrics_events):
    async with yolo_worker(app.state.redis_client, error="broken page"):
        page = await prepare_page(PDF, 1, "b00c", app.state.redis_client, LocalImageStorage(tmp_path))

    assert (page.page_idx, page.figures, page.figure_urls) == (1, [], [])
    queued, failed = metrics_events()
    assert queued["event_type"] == "detection_queued"
    assert (failed["event_type"], failed["data"]["error"]) == ("detection_error", "broken page")


async def test_a_worker_that_never_answers_is_waited_for_only_so_long(metrics_events):
    waited = []

    async def nothing_comes(keys, timeout):
        waited.append(timeout)

    result = await wait_for_result(SimpleNamespace(brpop=nothing_comes), str(uuid.uuid4()), timeout=300)

    assert waited == [300]
    assert (result.figures, result.error) == ([], "Timeout waiting for YOLO result")
    assert [e["event_type"] for e in metrics_events()] == ["detection_error"]
