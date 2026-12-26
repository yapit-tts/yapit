"""The gateway's client of the extraction service over its life, and a page whose site named no content type."""

import httpx

from yapit.gateway.document import defuddle_client
from yapit.gateway.document.types import SiteResponse


async def test_the_client_opens_at_startup_and_closes_once(monkeypatch):
    monkeypatch.setattr(defuddle_client, "_client", None)

    defuddle_client.init_defuddle_client("http://defuddle")
    client = defuddle_client._client
    assert (client.base_url, client.is_closed) == ("http://defuddle", False)

    await defuddle_client.close_defuddle_client()
    await defuddle_client.close_defuddle_client()
    assert client.is_closed


async def test_a_page_whose_site_named_no_type_is_extracted_without_one(monkeypatch):
    asked = []

    def service(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"markdown": "# Title\n\nText", "title": "T", "extraction_method": "static"})

    client = httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(service))
    monkeypatch.setattr(defuddle_client, "_client", client)

    extracted = await defuddle_client.extract_page(
        b"<p>", SiteResponse(url="https://a.b", status=200, content_type=None)
    )

    assert extracted == ("# Title\n\nText", "T", "static")
    assert "content-type" not in asked[0].headers
