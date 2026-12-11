"""The gateway's side of YOLO figure detection, against a real Redis."""

import uuid

from yapit.contracts import YOLO_RESULT, YoloResult
from yapit.gateway.document.yolo_client import wait_for_result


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
