"""What the gateway logs about a request it refused."""

import json
import logging
from contextlib import contextmanager

import pytest
from fastapi import Request
from loguru import logger

from yapit.gateway import logging_config
from yapit.gateway.auth import sign_anonymous_id
from yapit.gateway.exceptions import ValidationError
from yapit.gateway.logging_config import Throttle


@contextmanager
def captured_warnings():
    records: list[dict] = []
    sink = logger.add(lambda message: records.append(message.record), level="WARNING")
    try:
        yield records
    finally:
        logger.remove(sink)


@pytest.fixture
def anonymous_reader(_test_settings) -> dict[str, str]:
    return {
        "X-Anonymous-ID": "reader",
        "X-Anonymous-Token": sign_anonymous_id("reader", _test_settings.anonymous_session_secret),
    }


async def test_an_api_error_names_the_request_and_its_caller(client, real_auth, anonymous_reader):
    with captured_warnings() as records:
        response = await client.get("/v1/documents/batch/unknown-hash/status", headers=anonymous_reader)

    assert response.status_code == 404
    [record] = [r for r in records if r["message"].startswith("API error:")]
    extra = record["extra"]
    assert {k: extra.get(k) for k in ("method", "path", "status_code", "user_id")} == {
        "method": "GET",
        "path": "/v1/documents/batch/unknown-hash/status",
        "status_code": 404,
        "user_id": "anon-reader",
    }
    assert extra["request_id"]


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(
        logging_config, "validation_refusals", Throttle(logging_config.VALIDATION_WARNING_INTERVAL_S, clock)
    )
    return clock


def refusals(records: list[dict]) -> list[dict]:
    return [r["extra"] for r in records if r["message"].startswith("Request refused by validation")]


async def test_a_request_refused_by_validation_leaves_a_warning_saying_why(client, clock):
    with captured_warnings() as records:
        response = await client.post("/v1/documents/extraction/status", json={})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "extraction_id"]
    [refusal] = refusals(records)
    assert (refusal["method"], refusal["path"]) == ("POST", "/v1/documents/extraction/status")
    assert "extraction_id" in refusal["reason"]


async def test_a_polling_loop_refused_by_validation_leaves_one_warning_per_interval_counting_the_rest(client, clock):
    with captured_warnings() as records:
        for _ in range(30):
            await client.post("/v1/documents/extraction/status", json={})
            clock.now += 1
        clock.now += logging_config.VALIDATION_WARNING_INTERVAL_S
        await client.post("/v1/documents/extraction/status", json={})

    assert [r["held_back"] for r in refusals(records)] == [0, 29]


async def test_refusals_on_different_routes_are_held_back_apart(client, clock):
    with captured_warnings() as records:
        await client.post("/v1/documents/extraction/status", json={})
        await client.post("/v1/documents/text", json={})

    assert sorted(r["path"] for r in refusals(records)) == ["/v1/documents/extraction/status", "/v1/documents/text"]


async def test_refusals_on_one_route_are_held_back_together_whatever_ids_its_path_carries(client, clock):
    with captured_warnings() as records:
        await client.patch("/v1/documents/not-a-uuid", json={})
        await client.patch("/v1/documents/also-not-a-uuid", json={})

    [refusal] = refusals(records)
    assert refusal["path"] == "/v1/documents/not-a-uuid"


async def test_an_api_error_answers_with_its_status_and_reason(app):
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "app": app})

    response = await logging_config.api_error_handler(request, ValidationError("too many pages"))

    assert (response.status_code, json.loads(response.body)) == (422, {"detail": "too many pages"})


@pytest.mark.parametrize("level, logged_as", [(logging.WARNING, "WARNING"), (35, "Level 35")])
def test_what_a_library_logs_reaches_the_gateways_log(monkeypatch, level, logged_as):
    library = logging.getLogger("a-library")
    monkeypatch.setattr(library, "handlers", [logging_config.InterceptHandler()])
    monkeypatch.setattr(library, "propagate", False)

    with captured_warnings() as records:
        library.log(level, "the %s went away", "server")

    [record] = records
    assert (record["message"], record["level"].name) == ("the server went away", logged_as)
