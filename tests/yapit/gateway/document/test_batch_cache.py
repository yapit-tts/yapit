"""Tests for the shared AI extraction cache check and the batch path around it."""

from unittest.mock import AsyncMock

import pytest

from yapit.gateway.document.orchestration import check_extraction_cache
from yapit.gateway.document.types import ExtractedPage, ProcessorConfig
from yapit.gateway.storage import ImageStorage


def make_config(prefix: str = "gemini:high:v11") -> ProcessorConfig:
    return ProcessorConfig(
        slug="gemini",
        supported_mime_types=frozenset({"application/pdf"}),
        max_pages=10000,
        max_file_size=100 * 1024 * 1024,
        is_paid=True,
        output_token_multiplier=6,
        extraction_cache_prefix=prefix,
    )


def make_cached_page(markdown: str = "cached", images: list[str] | None = None) -> bytes:
    return ExtractedPage(markdown=markdown, images=images or []).model_dump_json().encode()


@pytest.fixture
def mock_cache():
    cache = AsyncMock()
    cache.batch_retrieve = AsyncMock(return_value={})
    cache.store = AsyncMock()
    return cache


@pytest.fixture
def mock_image_storage():
    storage = AsyncMock(spec=ImageStorage)
    storage.exists = AsyncMock(return_value=True)
    return storage


class TestCheckExtractionCache:
    @pytest.mark.asyncio
    async def test_all_cached(self, mock_cache, mock_image_storage):
        config = make_config()
        pages = {0, 1, 2}
        mock_cache.batch_retrieve = AsyncMock(
            return_value={
                config.extraction_cache_key("hash1", 0): make_cached_page("p0"),
                config.extraction_cache_key("hash1", 1): make_cached_page("p1"),
                config.extraction_cache_key("hash1", 2): make_cached_page("p2"),
            }
        )

        cached, uncached = await check_extraction_cache(config, "hash1", pages, mock_cache, mock_image_storage, "user1")

        assert len(cached) == 3
        assert uncached == set()

    @pytest.mark.asyncio
    async def test_partial_cache(self, mock_cache, mock_image_storage):
        config = make_config()
        pages = {0, 1, 2, 3}
        mock_cache.batch_retrieve = AsyncMock(
            return_value={
                config.extraction_cache_key("hash1", 0): make_cached_page("p0"),
                config.extraction_cache_key("hash1", 2): make_cached_page("p2"),
            }
        )

        cached, uncached = await check_extraction_cache(config, "hash1", pages, mock_cache, mock_image_storage, "user1")

        assert set(cached.keys()) == {0, 2}
        assert uncached == {1, 3}

    @pytest.mark.asyncio
    async def test_no_cache(self, mock_cache, mock_image_storage):
        config = make_config()

        cached, uncached = await check_extraction_cache(
            config, "hash1", {0, 1}, mock_cache, mock_image_storage, "user1"
        )

        assert cached == {}
        assert uncached == {0, 1}

    @pytest.mark.asyncio
    async def test_image_invalidation(self, mock_cache, mock_image_storage):
        """Cached pages with images are invalidated if images were deleted."""
        config = make_config()
        mock_cache.batch_retrieve = AsyncMock(
            return_value={
                config.extraction_cache_key("hash1", 0): make_cached_page("p0", images=["/images/hash1/0_0.png"]),
            }
        )
        mock_image_storage.exists = AsyncMock(return_value=False)

        cached, uncached = await check_extraction_cache(
            config, "hash1", {0, 1}, mock_cache, mock_image_storage, "user1"
        )

        assert cached == {}
        assert uncached == {0, 1}

    @pytest.mark.asyncio
    async def test_no_invalidation_without_images(self, mock_cache, mock_image_storage):
        """Cached pages without images are NOT invalidated even if image storage is empty."""
        config = make_config()
        mock_cache.batch_retrieve = AsyncMock(
            return_value={
                config.extraction_cache_key("hash1", 0): make_cached_page("p0", images=[]),
            }
        )
        mock_image_storage.exists = AsyncMock(return_value=False)

        cached, uncached = await check_extraction_cache(
            config, "hash1", {0, 1}, mock_cache, mock_image_storage, "user1"
        )

        assert set(cached.keys()) == {0}
        assert uncached == {1}
        mock_image_storage.exists.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_prefix_skips_cache(self, mock_cache, mock_image_storage):
        config = make_config(prefix=None)

        cached, uncached = await check_extraction_cache(
            config, "hash1", {0, 1}, mock_cache, mock_image_storage, "user1"
        )

        assert cached == {}
        assert uncached == {0, 1}
        mock_cache.batch_retrieve.assert_not_called()
