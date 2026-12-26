"""A yearly plan gives what the monthly plan of its tier gives, every month of its year."""

import asyncio
import itertools
from datetime import UTC, datetime, timedelta

import pytest

from yapit.gateway.auth import User, authenticate
from yapit.gateway.billing_sync import sync_subscription
from yapit.gateway.db import create_session
from yapit.gateway.domain_models import PlanTier, SubscriptionStatus, UsageType
from yapit.gateway.usage import record_usage

from .stripe_stand_in import deliver, invoice, invoice_line, subscription
from .test_billing_webhook import create_subscription, ensure_plan

# The days a subscription begun on 31 January 2027 is billed on when it is monthly.
DAYS = [
    datetime.fromisoformat(day).replace(tzinfo=UTC)
    for day in [
        "2027-01-31",
        "2027-02-28",
        "2027-03-31",
        "2027-04-30",
        "2027-05-31",
        "2027-06-30",
        "2027-07-31",
        "2027-08-31",
        "2027-09-30",
        "2027-10-31",
        "2027-11-30",
        "2027-12-31",
        "2028-01-31",
        "2028-02-29",
        "2028-03-31",
    ]
]
YEAR, NEXT_YEAR, YEAR_AFTER = DAYS[0], DAYS[12], datetime(2029, 1, 31, tzinfo=UTC)
DAY = timedelta(days=1)


class Reader:
    """A subscriber to Basic (1000 tokens and 100 voice characters a month), and what Stripe tells of them."""

    def __init__(self, app, client, stripe_api, name: str):
        self.app, self.client, self.stripe_api = app, client, stripe_api
        self.id, self.stripe_id = name, f"sub_{name}"

    async def use(self, tokens: int) -> None:
        async with create_session() as db:
            await record_usage(self.id, UsageType.ocr_tokens, tokens, db, reference_id="a-document")
            await record_usage(self.id, UsageType.premium_voice, tokens // 10, db)
            await record_usage(self.id, UsageType.server_kokoro, tokens, db)

    async def see(self, path: str = "subscription") -> dict:
        self.app.dependency_overrides[authenticate] = lambda: User(id=self.id, is_anonymous=False)
        response = await self.client.get(f"/v1/users/me/{path}")
        assert response.status_code == 200, response.text
        return response.json()

    async def balances(self) -> dict:
        seen = await self.see()
        return {key: seen[key] for key in ("plan", "limits", "usage", "extra_balances", "period")}

    async def available(self) -> int:
        seen = await self.see()
        balances = seen["extra_balances"]
        unused = max(0, seen["limits"]["ocr_tokens"] - seen["usage"]["ocr_tokens"])
        return unused + balances["rollover_tokens"] + balances["purchased_tokens"]

    async def update(self, start, end, price: str = "price_basic_y", status: str = "active") -> None:
        changed = subscription(self.stripe_id, price=price, start=start, end=end, status=status)
        self.stripe_api.subscriptions[self.stripe_id] = changed
        await self.accepts("customer.subscription.updated", changed)

    async def pay(self, start, end, following) -> None:
        """The invoice that renews the period from `start` to `end`."""
        renewal = invoice(
            f"in_{self.stripe_id}_{end:%Y%m%d}",
            self.stripe_id,
            reason="subscription_cycle",
            start=start,
            end=end,
            lines=[invoice_line(end, following)],
        )
        await self.accepts("invoice.payment_succeeded", renewal)

    async def accepts(self, event: str, data: dict) -> None:
        assert (await deliver(self.client, event, data)).json() == {"status": "ok"}

    async def sync(self) -> None:
        await sync_subscription(self.id, self.stripe_id, self.stripe_api.client)


@pytest.fixture
def subscribe(app, client, session, stripe_api, basic):
    async def subscribe(name: str = "yearly", start=YEAR, end=NEXT_YEAR, plan=basic, **balances) -> Reader:
        row = await create_subscription(
            session,
            user_id=name,
            plan_id=plan.id,
            stripe_subscription_id=f"sub_{name}",
            status=SubscriptionStatus.active,
            current_period_start=start,
            current_period_end=end,
            ever_paid=True,
        )
        for column, amount in balances.items():
            setattr(row, column, amount)
        await session.commit()
        stripe_api.subscriptions[f"sub_{name}"] = subscription(
            f"sub_{name}", price=plan.stripe_price_id_yearly, start=start, end=end, customer="cus_sub"
        )
        return Reader(app, client, stripe_api, name)

    return subscribe


@pytest.fixture
async def plus(session):
    return await ensure_plan(
        session, tier=PlanTier.plus, monthly_price_id="price_plus_m", yearly_price_id="price_plus_y", ocr_tokens=3000
    )


@pytest.mark.parametrize("rollover, carried", [(0, 4200), (9_999_000, 10_000_000)], ids=["from nothing", "to the cap"])
async def test_a_yearly_and_a_monthly_subscriber_have_the_same_balances_all_year(
    subscribe, set_time, rollover, carried
):
    # Idle months, one that eats into the rollover, one that goes through the top-up into debt.
    use = [400, 1000, 0, 0, 1700, 4000, 0, 100, 0, 0, 0, 900]
    start = {"rollover_tokens": rollover, "purchased_tokens": 300, "purchased_voice_chars": 30}
    yearly = await subscribe("yearly", **start)
    monthly = await subscribe("monthly", end=DAYS[1], **start)

    for month, tokens in enumerate(use):
        set_time(DAYS[month] + DAY)
        for reader in (yearly, monthly):
            if tokens:
                await reader.use(tokens)
        assert await yearly.balances() == await monthly.balances()

        set_time(DAYS[month + 1])
        await monthly.update(DAYS[month + 1], DAYS[month + 2], "price_basic_m")
        await monthly.pay(DAYS[month], DAYS[month + 1], DAYS[month + 2])
        if DAYS[month + 1] == NEXT_YEAR:
            await yearly.update(NEXT_YEAR, YEAR_AFTER)
            await yearly.pay(YEAR, NEXT_YEAR, YEAR_AFTER)
        assert await yearly.balances() == await monthly.balances()

    assert (await yearly.see())["extra_balances"]["rollover_tokens"] == carried


async def test_months_nobody_asked_for_anything_in_are_carried_over_by_the_next_request(subscribe, set_time):
    reader = await subscribe(purchased_tokens=300, purchased_voice_chars=30)
    set_time(YEAR)
    await reader.use(400)

    set_time(DAYS[8])
    for _ in range(2):
        assert (await reader.see())["extra_balances"] == {
            "rollover_tokens": 600 + 7 * 1000,
            "rollover_voice_chars": 60 + 7 * 100,
            "purchased_tokens": 300,
            "purchased_voice_chars": 30,
        }
        await reader.use(0)


@pytest.mark.parametrize("order", sorted(set(itertools.permutations(["update", "pay", "pay", "sync", "use"]))))
async def test_a_renewal_carries_the_year_over_once_in_whatever_order_it_arrives(subscribe, set_time, order):
    reader = await subscribe()
    set_time(YEAR)
    await reader.use(400)

    set_time(NEXT_YEAR + DAY)
    renewed = subscription(reader.stripe_id, price="price_basic_y", start=NEXT_YEAR, end=YEAR_AFTER)
    reader.stripe_api.subscriptions[reader.stripe_id] = renewed
    steps = {
        "update": lambda: reader.update(NEXT_YEAR, YEAR_AFTER),
        "pay": lambda: reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER),
        "sync": reader.sync,
        "use": lambda: reader.use(50),
    }
    for step in order:
        await steps[step]()

    assert await reader.available() == 12 * 1000 - 400 + 1000 - 50


async def test_a_renewal_paid_after_the_new_year_has_moved_on_adds_the_old_years_last_month(subscribe, set_time):
    reader = await subscribe()
    set_time(NEXT_YEAR)
    await reader.update(NEXT_YEAR, YEAR_AFTER)
    await reader.use(300)
    set_time(DAYS[13])
    assert await reader.available() == 11 * 1000 + 700 + 1000

    for _ in range(2):
        await reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER)
        assert await reader.available() == 12 * 1000 + 700 + 1000


async def test_an_old_renewal_delivered_again_changes_nothing(subscribe, set_time):
    reader = await subscribe("monthly", end=DAYS[1])
    for month in (1, 2):
        set_time(DAYS[month])
        await reader.pay(DAYS[month - 1], DAYS[month], DAYS[month + 1])
    before = await reader.balances()

    await reader.pay(DAYS[0], DAYS[1], DAYS[2])

    assert await reader.balances() == before
    assert before["extra_balances"]["rollover_tokens"] == 2000


async def test_a_renewal_the_previous_version_carried_over_is_not_carried_again(subscribe, set_time):
    reader = await subscribe("monthly", start=DAYS[1], end=DAYS[2], last_rollover_invoice_id="in_sub_monthly_20270228")
    set_time(DAYS[1])

    await reader.pay(DAYS[0], DAYS[1], DAYS[2])

    assert await reader.available() == 1000


async def test_a_renewal_under_way_while_the_version_changes_is_carried_over_once(subscribe, set_time):
    """The previous version had moved the subscription to its new period, and left no row where nothing was used."""
    reader = await subscribe("monthly", start=DAYS[1], end=DAYS[2])
    set_time(DAYS[1])

    for _ in range(2):
        await reader.pay(DAYS[0], DAYS[1], DAYS[2])

    assert await reader.available() == 1000 + 1000


async def test_requests_racing_into_a_new_month_carry_the_last_one_over_once(subscribe, set_time):
    reader = await subscribe()
    set_time(YEAR)
    await reader.use(400)

    set_time(DAYS[1])
    await asyncio.gather(*(reader.use(100) for _ in range(5)))

    seen = await reader.see()
    assert (seen["usage"]["ocr_tokens"], seen["extra_balances"]["rollover_tokens"]) == (500, 600)


async def test_a_renewal_whose_events_race_carries_the_year_over_once(subscribe, set_time, stripe_api):
    reader = await subscribe()
    set_time(YEAR)
    await reader.use(400)

    set_time(NEXT_YEAR + DAY)
    stripe_api.subscriptions[reader.stripe_id] = subscription(
        reader.stripe_id, price="price_basic_y", start=NEXT_YEAR, end=YEAR_AFTER
    )
    await asyncio.gather(
        reader.update(NEXT_YEAR, YEAR_AFTER),
        reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER),
        reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER),
        reader.sync(),
        reader.use(50),
    )

    assert await reader.available() == 12 * 1000 - 400 + 1000 - 50


@pytest.mark.parametrize("told_by", ["webhook", "sync"])
async def test_a_change_of_tier_counts_from_the_month_it_happens_in(subscribe, set_time, stripe_api, plus, told_by):
    reader = await subscribe()
    set_time(DAYS[2] + DAY)
    await reader.use(200)

    if told_by == "webhook":
        await reader.update(YEAR, NEXT_YEAR, "price_plus_y")
    else:
        stripe_api.subscriptions[reader.stripe_id] = subscription(
            reader.stripe_id, price="price_plus_y", start=YEAR, end=NEXT_YEAR
        )
        await reader.sync()

    assert await reader.available() == 2 * 1000 + 3000 - 200
    set_time(DAYS[3])
    assert await reader.available() == 2 * 1000 + (3000 - 200) + 3000


@pytest.mark.parametrize("paid_first", [True, False])
async def test_a_downgrade_at_the_renewal_leaves_the_old_year_its_tier(subscribe, set_time, plus, paid_first):
    reader = await subscribe(plan=plus)
    set_time(NEXT_YEAR)

    if paid_first:
        await reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER)
    await reader.update(NEXT_YEAR, YEAR_AFTER, "price_basic_y")
    if not paid_first:
        await reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER)

    assert await reader.available() == 12 * 3000 + 1000


@pytest.mark.parametrize("told_by", ["webhook", "sync"])
async def test_a_downgrade_heard_of_a_month_late_counts_from_the_renewal(
    subscribe, set_time, stripe_api, plus, told_by
):
    reader = await subscribe(plan=plus)
    set_time(DAYS[13])

    if told_by == "webhook":
        await reader.update(NEXT_YEAR, YEAR_AFTER, "price_basic_y")
    else:
        stripe_api.subscriptions[reader.stripe_id] = subscription(
            reader.stripe_id, price="price_basic_y", start=NEXT_YEAR, end=YEAR_AFTER
        )
        await reader.sync()
    await reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER)

    assert await reader.available() == 12 * 3000 + 1000 + 1000


@pytest.mark.parametrize("told_by", ["webhook", "sync"])
async def test_a_subscriber_whose_access_ended_keeps_what_was_carried_over_and_gets_no_new_month(
    subscribe, set_time, stripe_api, told_by
):
    reader = await subscribe()
    set_time(DAYS[2] + DAY)
    ended = stripe_api.subscriptions.pop(reader.stripe_id)
    if told_by == "webhook":
        await reader.accepts("customer.subscription.deleted", ended)
    else:
        await reader.sync()

    set_time(DAYS[5])
    seen = await reader.see()
    assert (seen["plan"]["tier"], seen["period"]) == ("free", None)
    await reader.use(500)

    # Access again: what is there now is what the ended year left, less what was used since.
    await reader.accepts("checkout.session.completed", _checkout(reader, stripe_api, "sub_again", DAYS[5], DAYS[6]))
    assert await reader.available() == 2 * 1000 - 500 + 1000


async def test_a_change_of_tier_told_with_the_end_of_access_opens_no_month(subscribe, set_time, plus):
    reader = await subscribe()
    set_time(DAYS[2])

    await reader.update(YEAR, NEXT_YEAR, "price_plus_y", status="canceled")

    seen = await reader.see()
    assert (seen["plan"]["tier"], seen["period"]) == ("free", None)


def _checkout(reader: Reader, stripe_api, stripe_id: str, start, end) -> dict:
    stripe_api.subscriptions[stripe_id] = subscription(
        stripe_id, price="price_basic_y", start=start, end=end, plan_tier="basic"
    )
    return {
        "object": "checkout.session",
        "mode": "subscription",
        "metadata": {"user_id": reader.id},
        "subscription": stripe_id,
        "customer": "cus_1",
    }


async def test_a_checkout_delivered_again_in_the_next_year_keeps_the_old_years_months(subscribe, set_time, stripe_api):
    reader = await subscribe()
    set_time(NEXT_YEAR)
    checkout = _checkout(reader, stripe_api, reader.stripe_id, NEXT_YEAR, YEAR_AFTER)

    await reader.accepts("checkout.session.completed", checkout)
    await reader.pay(YEAR, NEXT_YEAR, YEAR_AFTER)

    assert await reader.available() == 12 * 1000 + 1000


async def test_the_reader_sees_the_month_and_the_year(subscribe, set_time, kokoro):
    reader = await subscribe()
    set_time(YEAR + DAY)
    await reader.use(400)
    set_time(DAYS[1] + DAY)
    await reader.use(70)

    seen = await reader.see()
    assert [datetime.fromisoformat(seen["period"][edge]) for edge in ("start", "end")] == [DAYS[1], DAYS[2]]
    assert datetime.fromisoformat(seen["subscription"]["current_period_end"]) == NEXT_YEAR
    breakdown = await reader.see("usage-breakdown")
    assert [document["total_tokens"] for document in breakdown["ocr"]] == [70]
    assert [voice["total_chars"] for voice in breakdown["premium_voice"]] == [7]


async def test_an_extended_trial_goes_on_as_one_month(subscribe, set_time):
    reader = await subscribe(start=YEAR, end=YEAR + 3 * DAY, status=SubscriptionStatus.trialing)
    set_time(YEAR)
    await reader.use(400)
    await reader.update(YEAR, YEAR + 10 * DAY, status="trialing")
    set_time(YEAR + 5 * DAY)
    await reader.use(100)

    seen = await reader.see()
    assert (seen["usage"]["ocr_tokens"], seen["extra_balances"]["rollover_tokens"]) == (500, 0)
    assert datetime.fromisoformat(seen["period"]["end"]) == YEAR + 10 * DAY
    assert (await reader.see("usage-breakdown"))["ocr"][0]["total_tokens"] == 500
