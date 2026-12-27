"""The figures of documents, as the gateway serves them, and where its settings have it keep them."""

from pathlib import Path

import pytest

from yapit.gateway.deps import create_image_storage
from yapit.gateway.storage import R2ImageStorage

from .conftest import settings_changed


async def test_a_stored_figure_can_be_fetched_at_its_address(client, app):
    url = await app.state.image_storage.store("abc", "0.png", b"png")

    response = await client.get(url)

    assert (response.status_code, response.content) == (200, b"png")
    assert response.headers["content-type"] == "image/png"


@pytest.mark.parametrize("path", ["abc/1.png", "%2e%2e/outside.txt"], ids=["never stored", "outside the directory"])
async def test_nothing_else_is_served(client, app, _test_settings, path):
    await app.state.image_storage.store("abc", "0.png", b"png")
    (Path(_test_settings.images_dir).parent / "outside.txt").write_text("not a figure")

    assert (await client.get(f"/images/{path}")).status_code == 404


async def test_a_gateway_without_an_images_directory_serves_none(client, app):
    with settings_changed(app, images_dir=None):
        assert (await client.get("/images/abc/0.png")).status_code == 404


def test_the_settings_choose_where_figures_are_kept(_test_settings):
    r2 = {
        "image_storage_type": "r2",
        "r2_account_id": "acct",
        "r2_access_key_id": "id",
        "r2_secret_access_key": "secret",
        "r2_bucket_name": "figures",
        "r2_public_url": "https://images.test",
    }

    assert isinstance(create_image_storage(_test_settings.model_copy(update=r2)), R2ImageStorage)
    with pytest.raises(ValueError, match="floppy"):
        create_image_storage(_test_settings.model_copy(update={"image_storage_type": "floppy"}))
