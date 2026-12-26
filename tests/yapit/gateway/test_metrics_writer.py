"""Tests for the self-healing metrics writer.

The contract that matters: a metrics DB that is unreachable — at startup or
mid-life — must not disable metrics for the process lifetime. Events buffer
(bounded) and flush on recovery; only overflow beyond the cap is lost.
"""

import asyncio
import json
import time
from contextlib import contextmanager

import pytest
from loguru import logger

from tests.deadline import NEVER_S
from yapit.gateway import metrics


class FakePool:
    def __init__(self, db):
        self._db = db

    def acquire(self):
        return _FakeAcquire(self._db)

    async def close(self):
        pass


class _FakeAcquire:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def executemany(self, sql, rows):
        if not self._db["up"]:
            raise ConnectionError("db went away")
        self._db["rows"].extend(rows)


@pytest.fixture
def db(monkeypatch):
    """Fake DB reachable via a switchable `up` flag; started writer is torn down."""
    state = {"up": True, "rows": []}

    async def fake_create_pool(*args, **kwargs):
        if not state["up"]:
            raise ConnectionError("connection refused")
        return FakePool(state)

    monkeypatch.setattr(metrics.asyncpg, "create_pool", fake_create_pool)
    monkeypatch.setattr(metrics, "_pool", None)
    monkeypatch.setattr(metrics, "_write_queue", None)
    monkeypatch.setattr(metrics, "_writer_task", None)
    monkeypatch.setattr(metrics, "_database_url", "postgresql://fake")
    monkeypatch.setattr(metrics, "BATCH_INTERVAL_S", 0.01)
    monkeypatch.setattr(metrics, "RETRY_MIN_DELAY_S", 0.0)
    monkeypatch.setattr(metrics, "RETRY_MAX_DELAY_S", 0.0)
    return state


@pytest.fixture
async def stop_writer():
    yield
    if metrics._writer_task:
        metrics._writer_task.cancel()
        await asyncio.gather(metrics._writer_task, return_exceptions=True)


async def eventually(cond):
    deadline = time.monotonic() + NEVER_S
    while time.monotonic() < deadline:
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"condition not met within {NEVER_S}s")


@contextmanager
def failures_logged():
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(message.record["message"]), level="ERROR")
    try:
        yield messages
    finally:
        logger.remove(sink)


def event_types(db):
    return [row[1] for row in db["rows"]]


@pytest.mark.asyncio
async def test_healthy_path_writes_events(db, stop_writer):
    await metrics.start_metrics_writer()
    await metrics.log_event("synthesis_complete", text_length=42)

    await eventually(lambda: "synthesis_complete" in event_types(db))


@pytest.mark.asyncio
async def test_db_down_at_startup_recovers_without_restart(db, stop_writer):
    """The 2026-08-07 outage: DB unreachable when the gateway starts. Events
    logged during the outage must flush once the DB is reachable.
    """
    db["up"] = False
    await metrics.init_metrics_db("postgresql://fake")
    await metrics.start_metrics_writer()

    await metrics.log_event("synthesis_complete", text_length=1)
    await metrics.log_event("synthesis_complete", text_length=2)
    await asyncio.sleep(0.1)
    assert db["rows"] == []

    db["up"] = True
    await eventually(lambda: event_types(db).count("synthesis_complete") == 2)
    assert "warning" in event_types(db)  # outage-recovered event


@pytest.mark.asyncio
async def test_midlife_outage_buffers_and_flushes(db, stop_writer):
    await metrics.start_metrics_writer()
    await metrics.log_event("synthesis_complete", text_length=1)
    await eventually(lambda: event_types(db).count("synthesis_complete") == 1)

    db["up"] = False
    await metrics.log_event("synthesis_complete", text_length=2)
    await metrics.log_event("synthesis_complete", text_length=3)
    await asyncio.sleep(0.1)
    assert event_types(db).count("synthesis_complete") == 1

    db["up"] = True
    await eventually(lambda: event_types(db).count("synthesis_complete") == 3)


@pytest.mark.asyncio
async def test_buffer_overflow_drops_oldest_and_reports(db, stop_writer, monkeypatch):
    monkeypatch.setattr(metrics, "MAX_PENDING_EVENTS", 3)
    db["up"] = False
    await metrics.start_metrics_writer()

    for i in range(5):
        await metrics.log_event("synthesis_complete", text_length=i)
        await asyncio.sleep(0.03)  # let the writer drain each into the bounded buffer

    db["up"] = True
    await eventually(lambda: "warning" in event_types(db))

    # newest 3 survive, oldest 2 dropped
    kept = [row[5] for row in db["rows"] if row[1] == "synthesis_complete"]  # text_length column
    assert kept == [2, 3, 4]
    warning_data = json.loads(next(row[-1] for row in db["rows"] if row[1] == "warning"))
    assert warning_data["events_dropped"] == 2


@pytest.mark.asyncio
async def test_idle_writer_heartbeats(db, stop_writer, monkeypatch):
    """A writer with nothing to write still proves it is alive, so a quiet day and a
    dead pipeline stop looking the same in metrics_event.
    """
    monkeypatch.setattr(metrics, "HEARTBEAT_INTERVAL_S", 0.05)
    await metrics.start_metrics_writer()

    await eventually(lambda: event_types(db).count("heartbeat") >= 3)
    assert set(event_types(db)) == {"heartbeat"}


@pytest.mark.asyncio
async def test_cancellation_propagates(db, stop_writer):
    await metrics.start_metrics_writer()
    task = metrics._writer_task
    assert task is not None
    await asyncio.sleep(0)  # let the loop start before cancelling
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() or task.done()


async def test_what_is_logged_just_before_shutdown_is_written(db):
    await metrics.init_metrics_db("postgresql://fake")
    await metrics.start_metrics_writer()
    await metrics.log_event("synthesis_complete", text_length=1)
    await metrics.log_event("synthesis_complete", text_length=2)

    await metrics.stop_metrics_writer()

    assert event_types(db).count("synthesis_complete") == 2


async def test_shutdown_with_nothing_logged_does_not_need_the_database(db):
    await metrics.init_metrics_db("postgresql://fake")
    await metrics.start_metrics_writer()
    db["up"] = False

    await metrics.stop_metrics_writer()


async def test_events_buffered_in_an_outage_that_has_just_ended_are_written_at_shutdown(db, monkeypatch):
    monkeypatch.setattr(metrics, "RETRY_MAX_DELAY_S", 3600.0)
    await metrics.init_metrics_db("postgresql://fake")
    db["up"] = False
    await metrics.start_metrics_writer()
    with failures_logged() as failures:
        await metrics.log_event("synthesis_complete", text_length=1)
        await eventually(lambda: failures)

        db["up"] = True
        await metrics.stop_metrics_writer()

    assert event_types(db) == ["synthesis_complete"]


async def test_a_lasting_outage_is_logged_again_with_what_is_waiting(db, stop_writer, monkeypatch):
    monkeypatch.setattr(metrics, "DOWN_LOG_INTERVAL_S", 0.0)
    db["up"] = False
    await metrics.start_metrics_writer()

    with failures_logged() as failures:
        await metrics.log_event("synthesis_complete", text_length=1)
        await eventually(lambda: len(failures) >= 2)

    assert "still unavailable" in failures[1]
    assert "1 events buffered, 0 dropped" in failures[1]


async def test_a_down_database_is_left_alone_between_retries(db, stop_writer, monkeypatch):
    monkeypatch.setattr(metrics, "RETRY_MIN_DELAY_S", 3600.0)
    monkeypatch.setattr(metrics, "RETRY_MAX_DELAY_S", 3600.0)
    db["up"] = False
    await metrics.start_metrics_writer()
    with failures_logged() as failures:
        await metrics.log_event("synthesis_complete", text_length=1)
        await eventually(lambda: failures)

        db["up"] = True
        await metrics.log_event("synthesis_complete", text_length=2)
        await eventually(metrics._write_queue.empty)

    assert db["rows"] == []
