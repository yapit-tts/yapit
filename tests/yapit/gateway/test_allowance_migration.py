"""Subscribers in the middle of a year, from the rows the previous version wrote to the first request of this one."""

import datetime as dt
from datetime import datetime, timedelta

import psycopg
import pytest
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession
from testcontainers.postgres import PostgresContainer

from yapit.gateway import clock
from yapit.gateway.allowance import allowance_months
from yapit.gateway.domain_models import UsageType
from yapit.gateway.usage import get_available_usage, get_usage_summary, record_usage

from .test_auth_migration import alembic_config, create_database, upgrade_to_head, use_database

PREVIOUS_VERSION = "8e3f1a6c2b47"
NOW = datetime.now(dt.UTC).replace(microsecond=0)

# What the previous version let a subscriber use who had used 700 of Basic's 5,000,000 tokens.
LIMIT, USED, ROLLOVER, PURCHASED = 5_000_000, 700, 50, 20
LEFT = LIMIT - USED + ROLLOVER + PURCHASED


@pytest.fixture(scope="module")
def postgres():
    with PostgresContainer("postgres:16-alpine", driver="psycopg") as postgres:
        yield postgres


@pytest.fixture
def database(postgres, monkeypatch) -> str:
    """As the previous version left it, before anyone subscribed."""
    url = create_database(postgres)
    use_database(monkeypatch, url)
    command.upgrade(alembic_config(), PREVIOUS_VERSION)
    with psycopg.connect(url) as conn:
        conn.execute("""
            INSERT INTO plan (id, tier, name, premium_voice_characters, ocr_tokens, trial_days,
                              price_cents_monthly, price_cents_yearly, is_active)
            VALUES (100, 'basic', 'Basic', 0, 5000000, 3, 1000, 9000, true)
            """)
    return url


def subscribed(url: str, user: str, start: datetime, end: datetime, *, status: str = "active", used: int | None = USED):
    with psycopg.connect(url) as conn:
        conn.execute(
            """
            INSERT INTO usersubscription (user_id, plan_id, status, current_period_start, current_period_end,
                cancel_at_period_end, ever_paid, rollover_tokens, rollover_voice_chars, purchased_tokens,
                purchased_voice_chars, created, updated)
            VALUES (%s, 100, %s, %s, %s, false, true, %s, 0, %s, 0, now(), now())
            """,
            (user, status, start, end, ROLLOVER, PURCHASED),
        )
        if used is not None:
            conn.execute(
                """
                INSERT INTO usageperiod (user_id, plan_id, period_start, period_end,
                    server_kokoro_characters, premium_voice_characters, ocr_tokens)
                VALUES (%s, 100, %s, %s, 0, 0, %s)
                """,
                (user, start, end, used),
            )


def usage_rows(url: str) -> list[tuple]:
    with psycopg.connect(url) as conn:
        conn.execute("SET TIME ZONE 'UTC'")
        return conn.execute(
            "SELECT user_id, period_start, period_end, ocr_tokens FROM usageperiod ORDER BY user_id, period_start"
        ).fetchall()


def a_year_begun(days_ago: int) -> tuple[datetime, datetime]:
    start = NOW - timedelta(days=days_ago)
    start = start.replace(day=min(start.day, 28))
    return start, start.replace(year=start.year + 1)


@pytest.fixture
async def db(database):
    engine = create_async_engine(database.replace("postgresql://", "postgresql+asyncpg://"))
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


async def tokens_available(db) -> int:
    available, _ = await get_available_usage("reader", UsageType.ocr_tokens, db)
    assert available is not None
    return available


async def test_in_its_first_month_a_year_goes_on_with_what_was_left(database, db, monkeypatch):
    start, end = a_year_begun(days_ago=10)
    subscribed(database, "reader", start, end)

    upgrade_to_head()

    assert await tokens_available(db) == LEFT
    second_month = start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
    assert datetime.fromisoformat((await get_usage_summary("reader", db))["period"]["end"]) == second_month
    await record_usage("reader", UsageType.ocr_tokens, 100, db)
    assert await tokens_available(db) == LEFT - 100

    monkeypatch.setattr(clock, "now", lambda: second_month)
    assert await tokens_available(db) == LEFT - 100 + LIMIT


@pytest.mark.parametrize(
    "used, status",
    [(USED, "active"), (LIMIT, "active"), (None, "active"), (USED, "past_due")],
    ids=["some used", "all used", "never used", "payment overdue"],
)
async def test_later_a_year_starts_afresh_in_the_month_it_is_in(database, db, monkeypatch, used, status):
    start, end = a_year_begun(days_ago=100)
    subscribed(database, "reader", start, end, status=status, used=used)

    upgrade_to_head()

    assert await tokens_available(db) == LIMIT + ROLLOVER + PURCHASED
    await record_usage("reader", UsageType.ocr_tokens, 100, db)
    assert await tokens_available(db) == LIMIT + ROLLOVER + PURCHASED - 100

    following = next(month.start for month in allowance_months(start, end) if month.start > NOW)
    monkeypatch.setattr(clock, "now", lambda: following)
    assert await tokens_available(db) == LIMIT + ROLLOVER + PURCHASED - 100 + LIMIT


def test_a_month_a_trial_and_an_ended_year_keep_their_rows(database):
    subscribed(database, "monthly", NOW - timedelta(days=20), NOW + timedelta(days=11))
    subscribed(database, "trial", NOW - timedelta(days=1), NOW + timedelta(days=2), status="trialing")
    subscribed(database, "ended", *a_year_begun(days_ago=100), status="canceled")
    before = usage_rows(database)

    upgrade_to_head()

    assert usage_rows(database) == before


def test_the_month_a_year_is_in_is_the_one_the_gateway_works_out(database):
    """For a year begun on each of the last 365 days, and one Stripe has not renewed yet."""
    years = {}
    for days_ago in [*range(365), 370]:
        start = NOW - timedelta(days=days_ago)
        leap_day = (start.month, start.day) == (2, 29)
        end = start.replace(year=start.year + 1, day=28 if leap_day else start.day)
        years[f"{days_ago:03}"] = (start, end)
        subscribed(database, f"{days_ago:03}", start, end, used=None)

    upgrade_to_head()

    expected = [
        (user, month.start, month.end, 0)
        for user, year in years.items()
        for month in [[month for month in allowance_months(*year) if month.start <= NOW][-1]]
    ]
    assert usage_rows(database) == expected
