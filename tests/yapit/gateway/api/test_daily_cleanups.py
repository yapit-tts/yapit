"""What the gateway clears away once a day: guests who left, old usage, the space of dropped cache entries."""

import datetime as dt
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from yapit import gateway
from yapit.gateway.cache import CacheConfig, SqliteCache
from yapit.gateway.domain_models import Document, UsageLog, UsageType, UserPreferences


def days_ago(days: float) -> datetime:
    return datetime.now(tz=dt.UTC) - timedelta(days=days)


async def test_work_runs_daily_from_its_first_time_on_whether_or_not_it_failed(monkeypatch):
    class Shutdown(BaseException): ...

    slept: list[float] = []
    ran_after: list[float] = []

    async def sleep(seconds: float) -> None:
        if len(slept) == 3:
            raise Shutdown
        slept.append(seconds)

    async def work() -> None:
        ran_after.append(sum(slept))
        if len(ran_after) == 1:
            raise ConnectionError("database restarting")

    monkeypatch.setattr(gateway, "asyncio", SimpleNamespace(sleep=sleep))

    with pytest.raises(Shutdown):
        await gateway._daily("Cleanup", 60, work)

    day = 24 * 3600
    assert ran_after == [60, 60 + day, 60 + 2 * day]


async def test_a_guest_who_left_a_month_ago_is_deleted_with_everything_they_made(session, app):
    images = app.state.image_storage

    async def guest(user_id: str, *, created: float, played: float | None = None) -> None:
        session.add(
            Document(
                user_id=user_id,
                title=user_id,
                original_text="t",
                structured_content="{}",
                content_hash=user_id,
                created=days_ago(created),
                last_played_at=days_ago(played) if played is not None else None,
            )
        )
        await images.store(user_id, "0.png", b"png")

    await guest("anon-left", created=60, played=31)
    await guest("anon-never-played", created=31)
    await guest("anon-still-listening", created=60, played=29)
    await guest("anon-came-back", created=60)
    await guest("anon-came-back", created=1)
    await guest("account", created=600)
    for user_id in ("anon-left", "anon-still-listening", "anon-only-looked", "account", "account-without-documents"):
        session.add(UserPreferences(user_id=user_id))
    await session.commit()

    await gateway._delete_inactive_guests(images)

    remaining = {"anon-still-listening", "anon-came-back", "account"}
    assert set(await session.exec(select(Document.user_id))) == remaining
    assert set(await session.exec(select(UserPreferences.user_id))) == {
        "anon-still-listening",
        "account",
        "account-without-documents",
    }
    for user_id in remaining:
        assert await images.exists(user_id)
    assert not await images.exists("anon-left")

    await gateway._delete_inactive_guests(images)

    assert set(await session.exec(select(Document.user_id))) == remaining


async def test_usage_is_kept_for_31_days(session):
    for amount, days in [(1, 30.9), (2, 31.1)]:
        session.add(UsageLog(user_id="u", type=UsageType.server_kokoro, amount=amount, created=days_ago(days)))
    await session.commit()

    await gateway._delete_old_usage_log()
    await gateway._delete_old_usage_log()

    assert (await session.exec(select(UsageLog.amount))).all() == [1]


async def test_a_cache_that_cannot_be_vacuumed_leaves_the_others_to_theirs(tmp_path):
    broken, bloated = (SqliteCache(CacheConfig(path=tmp_path / name)) for name in ("broken", "bloated"))
    try:
        await (await broken._get_writer()).execute("DROP TABLE cache")
        for i in range(60):
            await bloated.store(str(i), b"d" * 100_000)
        for i in range(59):
            await bloated.delete(str(i))
        before = (await bloated.get_stats()).file_size_bytes

        await gateway._vacuum_caches([broken, bloated])

        assert (await bloated.get_stats()).file_size_bytes < before / 2
    finally:
        await broken.close()
        await bloated.close()
