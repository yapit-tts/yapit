"""Test user API endpoints."""

import asyncio
import datetime as dt
from datetime import date, datetime, timedelta

import pytest
from fastapi import status
from sqlalchemy import text

from yapit.gateway.db import create_session
from yapit.gateway.domain_models import (
    Document,
    TTSModel,
    UsageLog,
    UsageType,
    UserPreferences,
    UserVoiceStats,
    Voice,
)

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

    again = await client.put("/v1/users/me/scheme", json={"text": SCHEME_TEXT.replace("#b0b0b0", "#505050")})
    assert again.json()["set_at"] != stored["set_at"]
    assert [line.split(":")[0] for line in again.json()["faint"]] == [
        "`text-quiet` is faint on `background`",
        "`text-quiet` is faint on `surface`",
        "`text-quiet` is faint on `sidebar`",
    ]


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


@pytest.mark.asyncio
async def test_a_first_sign_in_sends_voices_and_scheme_at_once_and_keeps_both(client, as_test_user, session):
    session.add(UserPreferences(user_id=as_test_user.id, pinned_voices=["kokoro:af_heart"]))
    await session.flush()
    scheme = asyncio.create_task(client.put("/v1/users/me/scheme", json={"text": SCHEME_TEXT}))
    # The voices' row is not committed yet, so the scheme's request has to be waiting on it to have met it.
    async with create_session() as watcher, asyncio.timeout(10):
        while not (await watcher.exec(text("select count(*) from pg_locks where not granted"))).one()[0]:
            await asyncio.sleep(0.01)
    await session.commit()

    assert (await scheme).status_code == 200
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


async def test_stats_count_the_characters_of_a_document_that_are_spoken(client, as_test_user):
    await client.post("/v1/documents/text", json={"content": "# Title\n\nSome **bold** words.\n\n- An item"})

    stats = (await client.get("/v1/users/me/stats")).json()
    assert stats["total_characters"] == len("Title") + len("Some bold words.") + len("An item")


async def test_each_preference_is_updated_on_its_own(client, as_test_user):
    prompt = {"extraction_prompt": "Leave out the references."}
    for change in ({"auto_import_shared_documents": True}, {"default_documents_public": True}, prompt):
        await client.patch("/v1/users/me/preferences", json=change)

    everything = {
        "pinned_voices": [],
        "auto_import_shared_documents": True,
        "default_documents_public": True,
        "extraction_prompt": "Leave out the references.",
    }
    assert (await client.get("/v1/users/me/preferences")).json() == everything

    cleared = await client.patch("/v1/users/me/preferences", json={"extraction_prompt": ""})
    assert cleared.json() == everything | {"extraction_prompt": None}


# Anonymous sessions


@pytest.fixture
async def guest(client) -> dict:
    response = await client.post("/v1/users/anonymous-session")
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_guest_can_make_documents_with_the_session_they_are_issued(browser, guest):
    headers = {"X-Anonymous-ID": guest["id"], "X-Anonymous-Token": guest["token"]}

    created = await browser.post("/v1/documents/text", json={"content": "Hello."}, headers=headers)

    assert created.status_code == 201, created.text
    assert len((await browser.get("/v1/documents", headers=headers)).json()) == 1


async def test_claiming_needs_the_guests_token(client, as_test_user, guest):
    async def claim(token: str, **headers: str):
        return await client.post("/v1/users/claim-anonymous", json={"anonymous_token": token}, headers=headers)

    assert (await claim(guest["token"])).json() == {"claimed_documents": 0}
    assert (await claim("forged", **{"X-Anonymous-ID": guest["id"]})).status_code == 403
    assert (await claim(guest["token"], **{"X-Anonymous-ID": guest["id"]})).json() == {"claimed_documents": 0}


# What the reader has used


async def _add_voice(session) -> None:
    session.add(TTSModel(slug="kokoro", name="Kokoro", voices=[Voice(slug="af_heart", name="Heart", lang="en")]))
    await session.commit()


async def test_the_usage_breakdown_names_voices_and_documents_biggest_first(client, session, as_subscribed_user):
    await _add_voice(session)
    for title in ("The paper", "The same paper again"):
        session.add(
            Document(
                user_id=as_subscribed_user.id, title=title, original_text="", structured_content="{}", content_hash="h1"
            )
        )
    await session.commit()

    def used(type: UsageType, amount: int, reference: str, days_ago: int = 0, **details) -> None:
        created = datetime.now(tz=dt.UTC) - timedelta(days=days_ago)
        session.add(
            UsageLog(
                user_id=as_subscribed_user.id,
                type=type,
                amount=amount,
                reference_id=reference,
                details=details,
                created=created,
            )
        )

    used(UsageType.premium_voice, 30, "a", voice_slug="gone", model_slug="kokoro")
    used(UsageType.premium_voice, 40, "b", voice_slug="af_heart", model_slug="kokoro")
    used(UsageType.premium_voice, 50, "c", voice_slug="af_heart", model_slug="kokoro")
    used(UsageType.premium_voice, 7000, "d", days_ago=2, voice_slug="af_heart", model_slug="kokoro")
    used(UsageType.ocr_tokens, 5, "deleted-since", page_idx=0)
    used(UsageType.ocr_tokens, 100, "h1", page_idx=0)
    used(UsageType.ocr_tokens, 100, "h1", page_idx=1)
    await session.commit()

    breakdown = (await client.get("/v1/users/me/usage-breakdown")).json()

    assert [
        (v["voice_name"], v["voice_slug"], v["total_chars"], v["event_count"]) for v in breakdown["premium_voice"]
    ] == [
        ("Heart", "af_heart", 90, 2),
        (None, "gone", 30, 1),
    ]
    paper, deleted = breakdown["ocr"]
    assert (paper["total_tokens"], paper["page_count"]) == (200, 2)
    assert paper["document_title"] in ("The paper", "The same paper again")
    assert (deleted["content_hash"], deleted["document_id"], deleted["total_tokens"]) == ("deleted-since", None, 5)


async def test_the_usage_breakdown_is_empty_before_anything_is_used(client, as_subscribed_user):
    assert (await client.get("/v1/users/me/usage-breakdown")).json() == {"premium_voice": [], "ocr": []}


async def test_the_usage_breakdown_is_empty_without_a_subscription(client, as_test_user):
    assert (await client.get("/v1/users/me/usage-breakdown")).json() == {"premium_voice": [], "ocr": []}


async def test_engagement_adds_up_the_months_of_each_voice(client, session, as_test_user):
    nothing = (await client.get("/v1/users/me/engagement")).json()
    assert nothing == {
        "total_duration_ms": 0,
        "total_characters": 0,
        "total_synths": 0,
        "document_count": 0,
        "voices": [],
    }

    await _add_voice(session)
    for month, voice, duration_ms in ((1, "af_heart", 1000), (2, "af_heart", 4000), (2, "am_adam", 3000)):
        session.add(
            UserVoiceStats(
                user_id=as_test_user.id,
                voice_slug=voice,
                model_slug="kokoro",
                month=date(2026, month, 1),
                total_characters=10,
                total_duration_ms=duration_ms,
                synth_count=2,
            )
        )
    await session.commit()

    engagement = (await client.get("/v1/users/me/engagement")).json()

    assert (engagement["total_duration_ms"], engagement["total_characters"], engagement["total_synths"]) == (
        8000,
        30,
        6,
    )
    assert [(v["voice_name"], v["total_duration_ms"]) for v in engagement["voices"]] == [("Heart", 5000), (None, 3000)]
