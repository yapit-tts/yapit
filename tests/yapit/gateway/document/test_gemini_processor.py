"""Tests for GeminiExtractor.

Integration tests require GOOGLE_API_KEY. Run with: make test-gemini
Unit tests for retry logic run without API key.
"""

import asyncio
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from google.genai import errors as genai_errors
from google.genai import types

from yapit.contracts import YoloResult
from yapit.gateway.backoff import API_MAX_RETRIES
from yapit.gateway.document.processors import gemini
from yapit.gateway.document.processors.base import FALLBACK_INPUT_TOKENS, FALLBACK_OUTPUT_TOKENS
from yapit.gateway.document.processors.gemini import GeminiExtractor
from yapit.gateway.document.types import PageResult, PreparedPage
from yapit.gateway.storage import LocalImageStorage


def gemini_asyncio(sleep):
    """Asyncio as gemini sees it, with `sleep` faked.

    Patching asyncio.sleep itself would fake it for every task on the session's event loop.
    """
    return SimpleNamespace(sleep=sleep, gather=asyncio.gather)


FIXTURES_DIR = Path("tests/fixtures/documents")


@pytest.fixture
def extractor(tmp_path):
    """Create a GeminiExtractor instance for testing."""
    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        pytest.skip("Requires GOOGLE_API_KEY")
    assert api_key is not None  # narrowing for type checker (pytest.skip raises)

    mock_redis = AsyncMock()
    mock_redis.exists = AsyncMock(return_value=False)  # Not cancelled
    image_storage = LocalImageStorage(tmp_path / "images")
    prompt_path = Path(__file__).parents[4] / "yapit" / "gateway" / "document" / "prompts" / "extraction.txt"

    return GeminiExtractor(
        api_key=api_key,
        redis=mock_redis,
        image_storage=image_storage,
        prompt_path=prompt_path,
        resolution="low",
    )


def _mock_yolo_result() -> YoloResult:
    """Create a mock YOLO result with no figures detected."""
    return YoloResult(
        job_id=uuid.uuid4(),
        figures=[],
        page_width=612,
        page_height=792,
        worker_id="mock",
        processing_time_ms=0,
    )


async def collect_pages(extractor_iter):
    """Helper to collect all pages from an async iterator."""
    pages = {}
    async for result in extractor_iter:
        if result.page is not None:
            pages[result.page_idx] = result.page
    return pages


@pytest.mark.gemini
@pytest.mark.asyncio
async def test_extract_pdf(extractor):
    """Extract text from a PDF."""
    with open(FIXTURES_DIR / "minimal.pdf", "rb") as f:
        content = f.read()

    with (
        patch(
            "yapit.gateway.document.figures.enqueue_detection",
            new_callable=AsyncMock,
            return_value="mock-job-id",
        ),
        patch(
            "yapit.gateway.document.figures.wait_for_result",
            new_callable=AsyncMock,
            return_value=_mock_yolo_result(),
        ),
    ):
        pages = await collect_pages(
            extractor.extract(
                content=content,
                content_type="application/pdf",
                content_hash="test-minimal",
            )
        )

    assert pages
    assert pages[0].markdown.strip()


@pytest.mark.gemini
@pytest.mark.asyncio
async def test_extract_specific_pages(extractor):
    """Extract only requested pages from a multi-page PDF."""
    with open(FIXTURES_DIR / "multipage.pdf", "rb") as f:
        content = f.read()

    with (
        patch(
            "yapit.gateway.document.figures.enqueue_detection",
            new_callable=AsyncMock,
            return_value="mock-job-id",
        ),
        patch(
            "yapit.gateway.document.figures.wait_for_result",
            new_callable=AsyncMock,
            return_value=_mock_yolo_result(),
        ),
    ):
        pages = await collect_pages(
            extractor.extract(
                content=content,
                content_type="application/pdf",
                content_hash="test-specific",
                pages=[0, 2],  # Skip page 1
            )
        )

    assert set(pages.keys()) == {0, 2}


@pytest.mark.gemini
@pytest.mark.asyncio
async def test_extract_image(extractor):
    """Extract text from an image."""
    with open(FIXTURES_DIR / "test.png", "rb") as f:
        content = f.read()

    pages = await collect_pages(
        extractor.extract(
            content=content,
            content_type="image/png",
            content_hash="test-png",
        )
    )

    assert 0 in pages


# --- Unit tests for retry logic (no API key required) ---


def make_prepared_page(page_idx: int = 0) -> PreparedPage:
    """Create a PreparedPage for testing."""
    return PreparedPage(
        page_idx=page_idx,
        page_bytes=b"fake-pdf-bytes",
        figures=[],
        figure_urls=[],
    )


@pytest.fixture
def mock_extractor(tmp_path):
    """Create a GeminiExtractor with mocked client for unit testing."""
    mock_redis = AsyncMock()
    image_storage = LocalImageStorage(tmp_path / "images")
    prompt_path = Path(__file__).parents[4] / "yapit" / "gateway" / "document" / "prompts" / "extraction.txt"

    with patch("yapit.gateway.document.processors.gemini.genai.Client"):
        extractor = GeminiExtractor(
            api_key="fake-key-for-testing",
            redis=mock_redis,
            image_storage=image_storage,
            prompt_path=prompt_path,
            resolution="low",
        )
    return extractor


class TestRetryBehavior:
    """Tests for retry logic on API errors."""

    @pytest.mark.asyncio
    async def test_retries_on_429_rate_limit(self, mock_extractor):
        """Should retry on 429 rate limit and succeed on subsequent attempt."""
        mock_usage = Mock()
        mock_usage.prompt_token_count = 100
        mock_usage.candidates_token_count = 50
        mock_usage.thoughts_token_count = 10
        mock_usage.total_token_count = 160

        mock_candidate = Mock()
        mock_candidate.finish_reason = "STOP"
        mock_response = Mock()
        mock_response.text = "Extracted text"
        mock_response.usage_metadata = mock_usage
        mock_response.candidates = [mock_candidate]

        mock_extractor._client.aio.models.generate_content = AsyncMock(
            side_effect=[
                genai_errors.APIError(code=429, response_json={"error": {"message": "Rate limit"}}),
                genai_errors.APIError(code=429, response_json={"error": {"message": "Rate limit"}}),
                mock_response,
            ]
        )

        with patch.object(gemini, "asyncio", gemini_asyncio(mock_sleep := AsyncMock())):
            result = await mock_extractor._call_for_page(
                page=make_prepared_page(),
                content_hash="test-hash",
                user_id=None,
            )

        assert result.page is not None
        assert result.page.markdown == "Extracted text"
        assert mock_extractor._client.aio.models.generate_content.call_count == 3
        assert mock_sleep.call_count == 2

    @pytest.mark.asyncio
    async def test_retries_on_server_errors(self, mock_extractor):
        """Should retry on 500, 503, 504 server errors."""
        mock_usage = Mock()
        mock_usage.prompt_token_count = 100
        mock_usage.candidates_token_count = 50
        mock_usage.thoughts_token_count = 10
        mock_usage.total_token_count = 160

        mock_candidate = Mock()
        mock_candidate.finish_reason = "STOP"
        mock_response = Mock()
        mock_response.text = "Success after errors"
        mock_response.usage_metadata = mock_usage
        mock_response.candidates = [mock_candidate]

        for error_code in [500, 503, 504]:
            mock_extractor._client.aio.models.generate_content = AsyncMock(
                side_effect=[
                    genai_errors.APIError(code=error_code, response_json={"error": {"message": "Server error"}}),
                    mock_response,
                ]
            )

            with patch.object(gemini, "asyncio", gemini_asyncio(AsyncMock())):
                result = await mock_extractor._call_for_page(
                    page=make_prepared_page(),
                    content_hash="test-hash",
                    user_id=None,
                )

            assert result.page is not None, f"Should succeed after {error_code} retry"

    @pytest.mark.asyncio
    async def test_no_retry_on_400_bad_request(self, mock_extractor):
        """Should NOT retry on 400 bad request - fails immediately."""
        mock_extractor._client.aio.models.generate_content = AsyncMock(
            side_effect=genai_errors.APIError(code=400, response_json={"error": {"message": "Bad request"}})
        )

        result = await mock_extractor._call_for_page(
            page=make_prepared_page(),
            content_hash="test-hash",
            user_id=None,
        )

        assert result.page is None
        assert mock_extractor._client.aio.models.generate_content.call_count == 1

    @pytest.mark.asyncio
    async def test_no_retry_on_403_forbidden(self, mock_extractor):
        """Should NOT retry on 403 forbidden - fails immediately."""
        mock_extractor._client.aio.models.generate_content = AsyncMock(
            side_effect=genai_errors.APIError(code=403, response_json={"error": {"message": "Forbidden"}})
        )

        result = await mock_extractor._call_for_page(
            page=make_prepared_page(),
            content_hash="test-hash",
            user_id=None,
        )

        assert result.page is None
        assert mock_extractor._client.aio.models.generate_content.call_count == 1

    @pytest.mark.asyncio
    async def test_no_retry_on_404_not_found(self, mock_extractor):
        """Should NOT retry on 404 not found - fails immediately."""
        mock_extractor._client.aio.models.generate_content = AsyncMock(
            side_effect=genai_errors.APIError(code=404, response_json={"error": {"message": "Not found"}})
        )

        result = await mock_extractor._call_for_page(
            page=make_prepared_page(),
            content_hash="test-hash",
            user_id=None,
        )

        assert result.page is None
        assert mock_extractor._client.aio.models.generate_content.call_count == 1

    @pytest.mark.asyncio
    async def test_fails_after_max_retries_exhausted(self, mock_extractor):
        """Should return None after all retries exhausted."""
        mock_extractor._client.aio.models.generate_content = AsyncMock(
            side_effect=genai_errors.APIError(code=503, response_json={"error": {"message": "Unavailable"}})
        )

        with patch.object(gemini, "asyncio", gemini_asyncio(AsyncMock())):
            result = await mock_extractor._call_for_page(
                page=make_prepared_page(),
                content_hash="test-hash",
                user_id=None,
            )

        assert result.page is None
        assert mock_extractor._client.aio.models.generate_content.call_count == API_MAX_RETRIES

    @pytest.mark.asyncio
    async def test_retries_on_unexpected_exceptions(self, mock_extractor):
        """Should retry on unexpected exceptions (network errors, etc.)."""
        mock_usage = Mock()
        mock_usage.prompt_token_count = 100
        mock_usage.candidates_token_count = 50
        mock_usage.thoughts_token_count = 10
        mock_usage.total_token_count = 160

        mock_candidate = Mock()
        mock_candidate.finish_reason = "STOP"
        mock_response = Mock()
        mock_response.text = "Success"
        mock_response.usage_metadata = mock_usage
        mock_response.candidates = [mock_candidate]

        mock_extractor._client.aio.models.generate_content = AsyncMock(
            side_effect=[
                ConnectionError("Network failed"),
                mock_response,
            ]
        )

        with patch.object(gemini, "asyncio", gemini_asyncio(AsyncMock())):
            result = await mock_extractor._call_for_page(
                page=make_prepared_page(),
                content_hash="test-hash",
                user_id=None,
            )

        assert result.page is not None
        assert mock_extractor._client.aio.models.generate_content.call_count == 2


def answer(text: str | None, finish_reason: str = "STOP", usage: dict | None = None) -> types.GenerateContentResponse:
    parts = [{"text": text}] if text else []
    return types.GenerateContentResponse.model_validate(
        {
            "candidates": [{"content": {"parts": parts}, "finishReason": finish_reason}],
            "usageMetadata": usage,
        }
    )


class TestWhatGeminiAnswers:
    """What a page or picture becomes of Gemini's answer, and what it is billed."""

    async def page(self, extractor, response) -> PageResult:
        extractor._client.aio.models.generate_content = AsyncMock(return_value=response)
        return await extractor._call_for_page(page=make_prepared_page(), content_hash="h", user_id=None)

    async def test_a_page_google_blocks_says_so_in_its_place(self, mock_extractor):
        result = await self.page(mock_extractor, answer(None, "RECITATION"))
        assert result.page.markdown == "[Page 1 blocked by Google: RECITATION]"

    async def test_an_empty_page_stays_empty(self, mock_extractor):
        result = await self.page(mock_extractor, answer(None))
        assert result.page.markdown == ""

    async def test_an_answer_without_token_counts_is_billed_the_fallback(self, mock_extractor):
        result = await self.page(mock_extractor, answer("Text"))
        assert result.is_fallback
        assert (result.input_tokens, result.output_tokens) == (FALLBACK_INPUT_TOKENS, FALLBACK_OUTPUT_TOKENS)

    async def test_counts_that_do_not_add_up_are_billed_as_itemized(self, mock_extractor):
        usage = {"promptTokenCount": 10, "candidatesTokenCount": 3, "totalTokenCount": 99}
        result = await self.page(mock_extractor, answer("Text", usage=usage))
        assert (result.input_tokens, result.output_tokens, result.thoughts_tokens) == (10, 3, 0)

    @pytest.mark.parametrize("text", ["A cat.", None])
    async def test_a_picture_is_sent_with_its_type_and_the_prompt(self, mock_extractor, text):
        usage = {"promptTokenCount": 10, "candidatesTokenCount": 3, "totalTokenCount": 13}
        generate = AsyncMock(return_value=answer(text, usage=usage if text else None))
        mock_extractor._client.aio.models.generate_content = generate

        [result] = [r async for r in mock_extractor.extract(b"png", "image/png", "h", prompt_override="Describe.")]

        assert result.page.markdown == (text or "")
        prompt, picture = generate.call_args.kwargs["contents"]
        assert (prompt, picture.inline_data.mime_type) == ("Describe.", "image/png")

    async def test_a_connection_that_never_works_gives_the_page_up(self, mock_extractor):
        generate = AsyncMock(side_effect=ConnectionError("no route"))
        mock_extractor._client.aio.models.generate_content = generate

        with patch.object(gemini, "asyncio", gemini_asyncio(AsyncMock())):
            result = await mock_extractor._call_for_page(page=make_prepared_page(), content_hash="h", user_id=None)

        assert result.page is None
        assert generate.call_count == API_MAX_RETRIES
