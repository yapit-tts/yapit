"""Extraction through an OpenAI-compatible API, stood in for at the HTTP level."""

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pymupdf
import pytest

from yapit.gateway.document.processors import openai_compat
from yapit.gateway.document.processors.base import FALLBACK_INPUT_TOKENS, FALLBACK_OUTPUT_TOKENS
from yapit.gateway.document.processors.openai_compat import OpenAIExtractor, create_openai_config
from yapit.gateway.document.types import PreparedPage
from yapit.gateway.storage import LocalImageStorage

CONTENT = Path("tests/fixtures/documents/minimal.pdf").read_bytes()


@pytest.fixture
def api(tmp_path, monkeypatch):
    """The API: answers the queued responses in turn, and keeps the requests and the waits between them."""
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Extract this page.")
    extractor = OpenAIExtractor("http://vllm/v1", "key", "qwen", prompt, None, LocalImageStorage(tmp_path))
    api = SimpleNamespace(responses=[], requests=[], waits=[], extractor=extractor)

    def respond(request: httpx.Request) -> httpx.Response:
        api.requests.append(json.loads(request.content))
        response = api.responses.pop(0) if api.responses else httpx.Response(503)
        if isinstance(response, Exception):
            raise response
        return response

    async def sleep(seconds: float) -> None:
        api.waits.append(seconds)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    extractor._client = openai.AsyncOpenAI(
        base_url="http://vllm/v1", api_key="key", http_client=http_client, max_retries=0
    )
    real = openai_compat.asyncio
    monkeypatch.setattr(openai_compat, "asyncio", SimpleNamespace(sleep=sleep, get_running_loop=real.get_running_loop))
    return api


def answer(text: str | None = "Read text.", usage: dict | None = None) -> httpx.Response:
    choice = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}
    return httpx.Response(
        200,
        json={"id": "1", "object": "chat.completion", "created": 1, "model": "qwen", "choices": [choice]}
        | {"usage": usage},
    )


USAGE = {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}


async def extract_page(api):
    page = PreparedPage(page_idx=0, page_bytes=CONTENT, figures=[], figure_urls=[])
    return await api.extractor._call_for_page(page, "h", None)


async def test_a_page_is_sent_as_a_picture_with_the_prompt(api):
    api.responses = [answer(" Read text.\n", USAGE)]

    result = await extract_page(api)

    assert (result.page.markdown, result.input_tokens, result.output_tokens) == ("Read text.", 10, 3)
    [request] = api.requests
    picture, prompt = request["messages"][0]["content"]
    assert request["model"] == "qwen"
    assert prompt["text"].startswith("Extract this page.")
    header, data = picture["image_url"]["url"].split(",")
    assert header == "data:image/png;base64"
    sent = pymupdf.Pixmap(base64.b64decode(data))
    page = pymupdf.open(stream=CONTENT)[0].rect
    assert sent.width == pytest.approx(page.width / 72 * 200, abs=2)


async def test_a_picture_is_sent_as_it_is(api):
    api.responses = [answer(None)]

    [result] = [r async for r in api.extractor.extract(b"jpeg bytes", "image/jpeg", "h")]

    assert (result.page.markdown, result.input_tokens, result.output_tokens) == (
        "",
        FALLBACK_INPUT_TOKENS,
        FALLBACK_OUTPUT_TOKENS,
    )
    url = api.requests[0]["messages"][0]["content"][0]["image_url"]["url"]
    assert url == "data:image/jpeg;base64," + base64.b64encode(b"jpeg bytes").decode()


async def test_a_busy_or_unreachable_api_is_asked_again(api, metrics_events):
    api.responses = [httpx.Response(429), httpx.ConnectError("no route"), answer(usage=USAGE)]

    result = await extract_page(api)

    assert result.page.markdown == "Read text."
    assert len(api.waits) == 2
    assert [e["status_code"] for e in metrics_events() if e["event_type"] == "api_rate_limit"] == [429]


@pytest.mark.parametrize(
    ("responses", "asked"),
    [
        ([httpx.Response(400)], 1),
        ([httpx.Response(503)] * openai_compat.API_MAX_RETRIES, openai_compat.API_MAX_RETRIES),
        ([httpx.ConnectError("no route")] * openai_compat.API_MAX_RETRIES, openai_compat.API_MAX_RETRIES),
    ],
    ids=["refused", "down", "unreachable"],
)
async def test_a_page_the_api_does_not_read_is_given_up(api, responses, asked):
    api.responses = list(responses)

    result = await extract_page(api)

    assert result.page is None
    assert (len(api.requests), len(api.waits)) == (asked, asked - 1)


def test_two_models_do_not_share_what_they_extracted():
    qwen, other = create_openai_config("qwen", output_token_multiplier=4), create_openai_config("other")

    assert qwen.output_token_multiplier == 4
    assert not qwen.supports_batch
    assert qwen.extraction_cache_key("h", 0) != other.extraction_cache_key("h", 0)


async def test_an_api_out_of_credit_is_told_from_a_failing_one(api):
    alarms = []

    async def alarm() -> None:
        alarms.append("out of credit")

    api.extractor._on_out_of_credit = alarm
    api.responses = [httpx.Response(402, json={"error": {"code": "insufficient_quota"}}), httpx.Response(400)]

    assert (await extract_page(api)).error_status == 402
    assert (await extract_page(api)).error_status == 400
    assert alarms == ["out of credit"]
