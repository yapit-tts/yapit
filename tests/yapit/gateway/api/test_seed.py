"""What a start with DB_SEED=1 leaves in the database, with a speech server that lists its voices or does not."""

import httpx
import pytest
from sqlmodel import select

from yapit.gateway.domain_models import Plan, PlanTier, TTSModel
from yapit.gateway.seed import seed_database


@pytest.fixture
def speech_server(_test_settings):
    return _test_settings.model_copy(update={"openai_tts_base_url": "http://speech/v1", "openai_tts_model": "tts-1"})


def lists(*voices: str | dict) -> httpx.MockTransport:
    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://speech/v1/audio/voices"
        return httpx.Response(200, json={"voices": voices})

    return httpx.MockTransport(respond)


LISTS_NONE = httpx.MockTransport(lambda _request: httpx.Response(404))


async def offered(client) -> dict[str, dict[str, str]]:
    """The models a reader can choose, each with its voices' names by slug."""
    models = (await client.get("/v1/models")).json()
    return {model["name"]: {voice["slug"]: voice["name"] for voice in model["voices"]} for model in models}


async def test_seeding_again_changes_nothing_that_was_edited_since(client, session, _test_settings):
    await seed_database(session, _test_settings)
    [kokoro] = (await offered(client)).items()
    assert kokoro[0] == "Kokoro"
    assert kokoro[1]["af_heart"] == "Heart"
    basic = (await session.exec(select(Plan).where(Plan.tier == PlanTier.basic))).one()
    basic.price_cents_monthly = 1234
    session.add(basic)
    await session.commit()

    await seed_database(session, _test_settings)

    assert [kokoro] == list((await offered(client)).items())
    plans = {plan.tier: plan.price_cents_monthly for plan in await session.exec(select(Plan))}
    assert plans == {PlanTier.free: 0, PlanTier.voice: 300, PlanTier.basic: 1234}


@pytest.mark.parametrize(
    "voice", ["nova", {"name": "nova"}, {"voice_id": "nova"}, {"id": "nova"}], ids=["string", "name", "voice_id", "id"]
)
async def test_the_voices_a_speech_server_lists_are_offered(client, session, speech_server, voice):
    await seed_database(session, speech_server, lists(voice, "alloy"))

    assert (await offered(client))["tts-1"] == {"nova": "Nova", "alloy": "Alloy"}


@pytest.mark.parametrize("answer", [LISTS_NONE, lists()], ids=["cannot list", "lists none"])
async def test_a_speech_server_without_a_list_offers_the_configured_voices(client, session, speech_server, answer):
    settings = speech_server.model_copy(update={"openai_tts_voices": "nova, alloy,"})

    await seed_database(session, settings, answer)

    assert set((await offered(client))["tts-1"]) == {"nova", "alloy"}


async def test_a_speech_server_with_no_voices_known_is_not_offered(client, session, speech_server):
    await seed_database(session, speech_server, LISTS_NONE)

    assert set(await offered(client)) == {"Kokoro"}


async def test_the_voices_offered_follow_the_speech_server(client, session, speech_server):
    await seed_database(session, speech_server, lists("nova", "alloy"))

    renamed = speech_server.model_copy(update={"openai_tts_model": "tts-2"})
    await seed_database(session, renamed, lists("nova", "echo"))

    assert (await offered(client))["tts-2"] == {"nova": "Nova", "echo": "Echo"}


async def test_a_speech_server_taken_out_of_the_settings_is_offered_again_once_it_is_back(
    client, session, speech_server, _test_settings
):
    await seed_database(session, speech_server, lists("nova"))
    await seed_database(session, _test_settings)
    assert set(await offered(client)) == {"Kokoro"}

    await seed_database(session, speech_server, lists("nova"))

    assert (await offered(client))["tts-1"] == {"nova": "Nova"}


async def test_a_model_without_a_name_in_the_settings_is_the_servers(client, session, speech_server):
    await seed_database(session, speech_server.model_copy(update={"openai_tts_model": None}), lists("nova"))

    assert (await session.exec(select(TTSModel.name).where(TTSModel.slug == "openai-tts"))).one() == "Server TTS"
