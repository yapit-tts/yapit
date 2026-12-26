"""Where the figures of documents are kept: a directory the gateway serves, or a Cloudflare R2 bucket."""

import contextlib

import pytest

from yapit.gateway.storage import LocalImageStorage, R2ImageStorage


class Bucket:
    """An S3 bucket, as far as the gateway uses one: pages of two keys, and a session that opens clients on it."""

    def __init__(self):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.endpoint = None

    @contextlib.asynccontextmanager
    async def client(self, service: str, *, endpoint_url: str, **_options):
        assert service == "s3"
        self.endpoint = endpoint_url
        yield self

    async def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        assert Bucket == "figures"
        self.objects[Key] = (Body, ContentType)

    async def list_objects_v2(self, *, Bucket: str, Prefix: str, MaxKeys: int) -> dict:
        found = [key for key in self.objects if key.startswith(Prefix)][:MaxKeys]
        return {"KeyCount": len(found), "Contents": [{"Key": key} for key in found]}

    def get_paginator(self, operation: str):
        assert operation == "list_objects_v2"
        return self

    async def paginate(self, *, Bucket: str, Prefix: str):
        found = [{"Key": key} for key in self.objects if key.startswith(Prefix)]
        for start in range(0, len(found), 2):
            yield {"Contents": found[start : start + 2]}
        yield {}  # S3 leaves Contents out of an empty page

    async def delete_objects(self, *, Bucket: str, Delete: dict) -> None:
        for entry in Delete["Objects"]:
            del self.objects[entry["Key"]]


@pytest.fixture
def bucket() -> Bucket:
    return Bucket()


@pytest.fixture(params=["local", "r2"])
def storage(request, bucket, tmp_path):
    if request.param == "local":
        return LocalImageStorage(tmp_path)
    return R2ImageStorage(
        bucket,
        account_id="acct",
        access_key_id="id",
        secret_access_key="secret",
        bucket_name="figures",
        public_url="https://images.test/",
    )


async def test_a_documents_figures_are_there_until_they_are_deleted(storage):
    assert not await storage.exists("abc")
    for i in range(3):
        await storage.store("abc", f"{i}.png", b"png")
    await storage.store("abcdef", "0.png", b"png")
    assert await storage.exists("abc")

    await storage.delete_all("abc")

    assert not await storage.exists("abc")
    assert await storage.exists("abcdef")
    await storage.delete_all("abc")


async def test_a_figure_in_r2_is_at_the_public_address_of_its_key(bucket):
    storage = R2ImageStorage(
        bucket,
        account_id="acct",
        access_key_id="id",
        secret_access_key="secret",
        bucket_name="figures",
        public_url="https://images.test/",
    )

    url = await storage.store("abc", "0.webp", b"webp", content_type="image/webp")

    assert url == "https://images.test/abc/0.webp"
    assert bucket.objects == {"abc/0.webp": (b"webp", "image/webp")}
    assert bucket.endpoint == "https://acct.r2.cloudflarestorage.com"
