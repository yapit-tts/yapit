"""Test user API endpoints."""

import pytest
from fastapi import status

from yapit.gateway.domain_models import Document

# Preferences tests


@pytest.mark.asyncio
async def test_get_preferences_empty(client, as_test_user):
    """Test getting preferences when none exist."""
    response = await client.get("/v1/users/me/preferences")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["pinned_voices"] == []
    assert data["auto_import_shared_documents"] is False
    assert data["default_documents_public"] is False


@pytest.mark.asyncio
async def test_update_preferences(client, as_test_user):
    """Test updating preferences."""
    response = await client.patch(
        "/v1/users/me/preferences",
        json={"pinned_voices": ["kokoro:af_heart", "kokoro:am_fenrir"]},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["pinned_voices"] == ["kokoro:af_heart", "kokoro:am_fenrir"]

    # Verify persistence
    response = await client.get("/v1/users/me/preferences")
    assert response.json()["pinned_voices"] == ["kokoro:af_heart", "kokoro:am_fenrir"]


@pytest.mark.asyncio
async def test_update_preferences_overwrites(client, as_test_user):
    """Test that updating preferences overwrites the list."""
    await client.patch("/v1/users/me/preferences", json={"pinned_voices": ["voice1"]})
    response = await client.patch("/v1/users/me/preferences", json={"pinned_voices": ["voice2"]})
    assert response.json()["pinned_voices"] == ["voice2"]


# Custom scheme tests

SCHEME_COLOURS = {
    "background": "#101010",
    "surface": "#181818",
    "sidebar": "#141414",
    "border": "#404040",
    "text": "#f0f0f0",
    "text-quiet": "#b0b0b0",
    "primary": "oklch(0.7 0.11 140)",
    "on-primary": "#000000",
    "highlight": "#202020",
    "success": "rgb(80 200 80)",
    "warning": "#ccaa00",
    "error": "#ff5555",
    "working": "hsl(40 90% 60%)",
}
SCHEME_TEXT = "\n".join(["mode: dark", *(f"{name}: {colour}" for name, colour in SCHEME_COLOURS.items())])


@pytest.mark.asyncio
async def test_a_sent_scheme_is_the_accounts_and_each_send_is_told_apart(client, as_test_user):
    assert (await client.get("/v1/users/me/scheme")).json() is None

    sent = await client.put("/v1/users/me/scheme", json={"text": f"Here it is:\n```\n{SCHEME_TEXT}\n```"})
    assert sent.status_code == status.HTTP_200_OK
    assert sent.json()["faint"] == []

    stored = (await client.get("/v1/users/me/scheme")).json()
    assert stored == {"mode": "dark", "colours": SCHEME_COLOURS, "set_at": sent.json()["set_at"]}
    assert list(stored["colours"]) == list(SCHEME_COLOURS)

    again = await client.put("/v1/users/me/scheme", json={"text": SCHEME_TEXT})
    assert again.json()["set_at"] != stored["set_at"]


@pytest.mark.asyncio
async def test_a_refused_scheme_leaves_the_one_that_was_set(client, as_test_user):
    await client.put("/v1/users/me/scheme", json={"text": SCHEME_TEXT})

    bad = SCHEME_TEXT.replace("#181818", "url(https://evil.example/x)").replace("error: #ff5555", "")
    refused = await client.put("/v1/users/me/scheme", json={"text": bad})

    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert refused.json()["detail"]["message"].splitlines() == [
        (
            "`surface: url(https://evil.example/x)` could not be read. "
            "A colour is hex, rgb(), hsl() or oklch() with plain numbers in it."
        ),
        "Missing: `error`.",
    ]
    assert (await client.get("/v1/users/me/scheme")).json()["colours"] == SCHEME_COLOURS


@pytest.mark.asyncio
async def test_a_scheme_and_the_other_preferences_leave_each_other_alone(client, as_test_user):
    await client.patch("/v1/users/me/preferences", json={"pinned_voices": ["kokoro:af_heart"]})
    await client.put("/v1/users/me/scheme", json={"text": SCHEME_TEXT})
    await client.patch("/v1/users/me/preferences", json={"default_documents_public": True})

    assert (await client.get("/v1/users/me/preferences")).json()["pinned_voices"] == ["kokoro:af_heart"]
    assert (await client.get("/v1/users/me/scheme")).json()["colours"] == SCHEME_COLOURS


# Stats tests


@pytest.mark.asyncio
async def test_get_stats_empty(client, as_test_user):
    """Test getting stats with no documents."""
    response = await client.get("/v1/users/me/stats")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["total_audio_ms"] == 0
    assert data["total_characters"] == 0
    assert data["document_count"] == 0


@pytest.mark.asyncio
async def test_get_stats_with_documents(client, as_test_user, session, test_user):
    """Test getting stats with documents."""
    doc = Document(
        user_id=test_user.id,
        title="Test Doc",
        original_text="Hello world",
        structured_content="{}",
        audio_characters=len("Hello world") + len("Testing stats"),
    )
    session.add(doc)
    await session.commit()

    response = await client.get("/v1/users/me/stats")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["total_audio_ms"] > 0
    assert data["total_characters"] == len("Hello world") + len("Testing stats")
    assert data["document_count"] == 1
