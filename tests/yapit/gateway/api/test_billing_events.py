"""Billing as Stripe drives it: signed events posted to the webhook, and what the subscriber then sees."""

import datetime as dt
from datetime import datetime, timedelta

import pytest
import stripe
from sqlmodel import select

from yapit.gateway.deps import get_stripe_client
from yapit.gateway.domain_models import PlanTier, SubscriptionStatus, UsagePeriod, UserSubscription

from .conftest import settings_changed
from .stripe_stand_in import WEBHOOK_SECRET, StripeApi, deliver, invoice, invoice_line, subscription
from .test_billing_webhook import create_subscription, ensure_plan

THIS_CYCLE = datetime(2026, 3, 1, tzinfo=dt.UTC)
NEXT_CYCLE = datetime(2026, 4, 1, tzinfo=dt.UTC)
CYCLE_AFTER = datetime(2026, 5, 1, tzinfo=dt.UTC)


@pytest.fixture
def stripe_api(app):
    api = StripeApi()
    app.dependency_overrides[get_stripe_client] = lambda: api.client
    with settings_changed(app, stripe_webhook_secret=WEBHOOK_SECRET):
        yield api
    app.dependency_overrides.pop(get_stripe_client)


@pytest.fixture
async def basic(session):
    return await ensure_plan(
        session,
        tier=PlanTier.basic,
        monthly_price_id="price_basic_m",
        yearly_price_id="price_basic_y",
        ocr_tokens=1000,
        premium_voice_characters=100,
    )


@pytest.fixture
async def subscriber(session, as_test_user, basic):
    """The signed-in reader, subscribed to Basic for this cycle."""
    return await create_subscription(
        session,
        user_id=as_test_user.id,
        plan_id=basic.id,
        stripe_subscription_id="sub_1",
        status=SubscriptionStatus.active,
        current_period_start=THIS_CYCLE,
        current_period_end=NEXT_CYCLE,
        ever_paid=True,
        highest_tier_subscribed=PlanTier.basic,
    )


async def my_subscription(client) -> dict:
    response = await client.get("/v1/users/me/subscription")
    assert response.status_code == 200, response.text
    return response.json()


def renewal(**changes) -> dict:
    """The invoice that ends this cycle and opens the next."""
    next_cycle = [invoice_line(NEXT_CYCLE, CYCLE_AFTER)]
    fields = {"reason": "subscription_cycle", "start": THIS_CYCLE, "end": NEXT_CYCLE, "lines": next_cycle} | changes
    return invoice("in_1", "sub_1", **fields)


# From checkout to cancellation


async def test_a_reader_is_subscribed_once_their_checkout_completes(client, as_test_user, basic, stripe_api):
    stripe_api.subscriptions["sub_1"] = subscription(
        "sub_1", price="price_basic_m", start=THIS_CYCLE, end=NEXT_CYCLE, plan_tier="basic"
    )
    checkout = {
        "object": "checkout.session",
        "mode": "subscription",
        "metadata": {"user_id": as_test_user.id},
        "subscription": "sub_1",
        "customer": "cus_1",
    }

    response = await deliver(client, "checkout.session.completed", checkout)

    assert response.json() == {"status": "ok"}
    summary = await my_subscription(client)
    assert (summary["plan"]["tier"], summary["subscription"]["status"]) == ("basic", "active")
    assert datetime.fromisoformat(summary["period"]["end"]) == NEXT_CYCLE


@pytest.mark.parametrize(
    "checkout, bought",
    [
        ({"mode": "payment"}, {"plan_tier": "basic"}),
        ({"metadata": {}}, {"plan_tier": "basic"}),
        ({}, {}),
        ({}, {"plan_tier": "plus"}),
    ],
    ids=["a one-time payment", "no reader named", "no plan named", "a plan we do not sell"],
)
async def test_a_checkout_that_names_no_plan_of_ours_subscribes_nobody(
    client, as_test_user, basic, stripe_api, checkout, bought
):
    stripe_api.subscriptions["sub_1"] = subscription("sub_1", price=None, start=THIS_CYCLE, end=NEXT_CYCLE, **bought)
    completed = {
        "object": "checkout.session",
        "mode": "subscription",
        "metadata": {"user_id": as_test_user.id},
        "subscription": "sub_1",
        "customer": "cus_1",
    }

    response = await deliver(client, "checkout.session.completed", completed | checkout)

    assert response.json() == {"status": "ok"}
    assert (await my_subscription(client))["subscription"] is None


async def test_a_subscription_at_a_price_we_do_not_know_subscribes_nobody(client, as_test_user, basic, stripe_api):
    made_by_hand = subscription(
        "sub_1", price="price_unknown", start=THIS_CYCLE, end=NEXT_CYCLE, user_id=as_test_user.id
    )
    stripe_api.subscriptions["sub_1"] = made_by_hand

    response = await deliver(client, "customer.subscription.created", made_by_hand)

    assert response.json() == {"status": "ok"}
    assert (await my_subscription(client))["subscription"] is None


async def test_an_update_without_a_price_keeps_the_plan(client, subscriber, stripe_api):
    updated = subscription("sub_1", price=None, start=NEXT_CYCLE, end=CYCLE_AFTER, status="past_due")
    stripe_api.subscriptions["sub_1"] = updated

    await deliver(client, "customer.subscription.updated", updated)

    summary = await my_subscription(client)
    assert (summary["plan"]["tier"], summary["subscription"]["status"]) == ("basic", "past_due")


async def test_a_subscription_deleted_at_stripe_ends_here(client, subscriber, stripe_api):
    ended = subscription("sub_1", price="price_basic_m", start=THIS_CYCLE, end=NEXT_CYCLE, status="canceled")

    await deliver(client, "customer.subscription.deleted", ended)

    summary = await my_subscription(client)
    assert (summary["plan"]["tier"], summary["subscription"]["status"]) == ("free", "canceled")


# Renewal: what the old cycle left unused is carried into the new one


async def test_a_renewal_carries_over_what_was_left_and_starts_an_empty_cycle(client, session, subscriber, stripe_api):
    session.add(
        UsagePeriod(
            user_id=subscriber.user_id,
            period_start=THIS_CYCLE,
            period_end=NEXT_CYCLE,
            ocr_tokens=400,
            premium_voice_characters=30,
        )
    )
    await session.commit()

    await deliver(client, "invoice.payment_succeeded", renewal())

    summary = await my_subscription(client)
    assert datetime.fromisoformat(summary["period"]["start"]) == NEXT_CYCLE
    assert summary["usage"]["ocr_tokens"] == 0
    assert summary["extra_balances"]["rollover_tokens"] == 600
    assert summary["extra_balances"]["rollover_voice_chars"] == 70


async def test_what_was_left_adds_up_only_so_far(client, session, subscriber, stripe_api):
    subscriber.rollover_tokens, subscriber.rollover_voice_chars = 9_999_500, 999_950
    await session.commit()

    await deliver(client, "invoice.payment_succeeded", renewal())

    balances = (await my_subscription(client))["extra_balances"]
    assert (balances["rollover_tokens"], balances["rollover_voice_chars"]) == (10_000_000, 1_000_000)


async def test_a_renewal_stripe_delivers_twice_carries_over_once(client, subscriber, stripe_api):
    for _ in range(2):
        await deliver(client, "invoice.payment_succeeded", renewal())

    balances = (await my_subscription(client))["extra_balances"]
    assert (balances["rollover_tokens"], balances["rollover_voice_chars"]) == (1000, 100)


async def test_what_was_left_pays_off_debt_first(client, session, subscriber, stripe_api):
    subscriber.rollover_tokens, subscriber.rollover_voice_chars = -300, -250
    await session.commit()

    await deliver(client, "invoice.payment_succeeded", renewal())

    balances = (await my_subscription(client))["extra_balances"]
    assert (balances["rollover_tokens"], balances["rollover_voice_chars"]) == (700, -150)


async def test_a_cycle_used_up_carries_nothing_over(client, session, subscriber, stripe_api):
    session.add(
        UsagePeriod(
            user_id=subscriber.user_id,
            period_start=THIS_CYCLE,
            period_end=NEXT_CYCLE,
            ocr_tokens=1000,
            premium_voice_characters=100,
        )
    )
    await session.commit()

    await deliver(client, "invoice.payment_succeeded", renewal())

    balances = (await my_subscription(client))["extra_balances"]
    assert (balances["rollover_tokens"], balances["rollover_voice_chars"]) == (0, 0)


async def test_a_plan_without_metered_usage_carries_nothing_over(client, session, subscriber, basic, stripe_api):
    basic.ocr_tokens = basic.premium_voice_characters = 0
    subscriber.rollover_tokens, subscriber.rollover_voice_chars = 50, 5
    await session.commit()

    await deliver(client, "invoice.payment_succeeded", renewal())

    balances = (await my_subscription(client))["extra_balances"]
    assert (balances["rollover_tokens"], balances["rollover_voice_chars"]) == (50, 5)


async def test_the_new_cycle_is_read_off_the_subscription_line_not_a_proration(client, subscriber, stripe_api):
    mid_cycle = invoice_line(THIS_CYCLE + timedelta(days=10), NEXT_CYCLE, proration=True)
    without_period = invoice_line(NEXT_CYCLE, CYCLE_AFTER) | {"period": None}

    await deliver(
        client,
        "invoice.payment_succeeded",
        renewal(lines=[mid_cycle, without_period, invoice_line(NEXT_CYCLE, CYCLE_AFTER)]),
    )

    period = (await my_subscription(client))["period"]
    assert datetime.fromisoformat(period["start"]) == NEXT_CYCLE
    assert datetime.fromisoformat(period["end"]) == CYCLE_AFTER


async def test_a_renewal_with_only_prorations_leaves_the_cycle(client, subscriber, stripe_api):
    mid_cycle = invoice_line(THIS_CYCLE + timedelta(days=10), NEXT_CYCLE, proration=True)

    await deliver(client, "invoice.payment_succeeded", renewal(lines=[mid_cycle]))

    assert datetime.fromisoformat((await my_subscription(client))["period"]["start"]) == THIS_CYCLE


# Failed payments


async def test_a_failed_payment_marks_the_subscription_past_due(client, subscriber, stripe_api):
    await deliver(client, "invoice.payment_failed", renewal())

    assert (await my_subscription(client))["subscription"]["status"] == "past_due"


@pytest.mark.parametrize("subscription_id, reason", [(None, "manual"), ("sub_other", "subscription_cycle")])
async def test_a_failed_payment_for_something_else_leaves_the_subscription(
    client, subscriber, stripe_api, subscription_id, reason
):
    failed = invoice("in_1", subscription_id, reason=reason, start=THIS_CYCLE, end=NEXT_CYCLE, lines=[])

    response = await deliver(client, "invoice.payment_failed", failed)

    assert response.json() == {"status": "ok"}
    assert (await my_subscription(client))["subscription"]["status"] == "active"


# What the reader asks for: plans, checkout, the portal


async def test_the_plans_on_offer_are_listed(client, session, basic):
    retired = await ensure_plan(session, tier=PlanTier.max, monthly_price_id="m", yearly_price_id="y")
    retired.is_active = False
    await session.commit()

    plans = (await client.get("/v1/billing/plans")).json()

    assert [(p["tier"], p["price_cents_monthly"], p["ocr_tokens"]) for p in plans] == [("basic", 1000, 1000)]


async def test_the_portal_opens_for_the_subscribers_own_customer(client, subscriber, stripe_api):
    response = await client.post("/v1/billing/portal", headers={"origin": "http://localhost:5173"})

    assert response.json() == {"portal_url": "https://portal.test/p"}
    [(_, _, form)] = stripe_api.requests
    assert form == {"customer": "cus_sub", "return_url": "http://localhost:5173/subscription"}


async def test_the_portal_is_for_subscribers(client, as_test_user, stripe_api):
    response = await client.post("/v1/billing/portal", headers={"origin": "http://localhost:5173"})

    assert (response.status_code, response.json()["detail"]) == (400, "No active subscription")


SUBSCRIBE = {"json": {"tier": "basic", "interval": "monthly"}, "headers": {"origin": "http://localhost:5173"}}


async def test_no_second_checkout_while_stripe_cannot_say_whether_the_first_still_runs(client, subscriber, stripe_api):
    stripe_api.down = True

    response = await client.post("/v1/billing/subscribe", **SUBSCRIBE)

    assert response.status_code == 503
    assert not [path for _, path, _ in stripe_api.requests if "checkout" in path]


async def test_a_checkout_stripe_refuses_is_not_retried(client, as_test_user, basic, stripe_api):
    with pytest.raises(stripe.InvalidRequestError):
        await client.post("/v1/billing/subscribe", **SUBSCRIBE)

    assert [path for _, path, _ in stripe_api.requests] == ["/v1/checkout/sessions"]


async def test_billing_that_is_not_set_up_says_so(client, app, as_test_user):
    assert (await client.post("/v1/billing/subscribe", **SUBSCRIBE)).status_code == 503

    app.dependency_overrides[get_stripe_client] = lambda: StripeApi().client
    try:
        response = await deliver(client, "invoice.payment_failed", {})
    finally:
        app.dependency_overrides.pop(get_stripe_client)
    assert (response.status_code, response.json()["detail"]) == (503, "Webhook secret not configured")


# The subscription page asks Stripe whether a downgrade waits


@pytest.mark.parametrize("schedule, pending", [("sub_sched_1", True), (None, False)])
async def test_a_deferred_downgrade_is_shown_as_pending(client, subscriber, stripe_api, schedule, pending):
    stripe_api.subscriptions["sub_1"] = subscription(
        "sub_1", price="price_basic_m", start=THIS_CYCLE, end=NEXT_CYCLE, schedule=schedule
    )

    assert (await my_subscription(client))["schedule_pending"] is pending


async def test_the_subscription_is_shown_while_stripe_is_down(client, subscriber, stripe_api):
    stripe_api.down = True

    summary = await my_subscription(client)

    assert summary["subscription"]["status"] == "active"
    assert summary["schedule_pending"] is False


async def test_a_subscription_stripe_never_knew_has_nothing_pending(client, session, subscriber, stripe_api):
    subscriber.stripe_subscription_id = None
    await session.commit()

    assert (await my_subscription(client))["schedule_pending"] is False
    assert stripe_api.requests == []


async def test_a_self_hosted_yapit_shows_no_limits(client, app, as_test_user):
    with settings_changed(app, billing_enabled=False):
        summary = await my_subscription(client)

    assert summary["billing_enabled"] is False
    assert set(summary["limits"].values()) == {None}


# Deleting the account


async def test_deleting_the_account_cancels_the_subscription_and_keeps_its_record_unnamed(
    client, session, subscriber, stripe_api
):
    stripe_api.subscriptions["sub_1"] = subscription("sub_1", price="price_basic_m", start=THIS_CYCLE, end=NEXT_CYCLE)

    response = await client.delete("/v1/users/me")

    assert response.status_code == 204
    assert stripe_api.subscriptions["sub_1"]["status"] == "canceled"
    session.expunge_all()
    [kept] = (await session.exec(select(UserSubscription))).all()
    assert kept.user_id.startswith("deleted-") and kept.stripe_subscription_id == "sub_1"


async def test_the_account_goes_even_when_stripe_no_longer_has_the_subscription(
    client, session, subscriber, stripe_api
):
    response = await client.delete("/v1/users/me")

    assert response.status_code == 204
    session.expunge_all()
    assert await session.get(UserSubscription, "test-user-123") is None


async def test_a_status_yapit_does_not_know_is_left_for_stripe_to_send_again(client, session, subscriber, stripe_api):
    paused = subscription("sub_1", price="price_basic_m", start=THIS_CYCLE, end=NEXT_CYCLE) | {"status": "paused"}
    stripe_api.subscriptions["sub_1"] = paused

    response = await deliver(client, "customer.subscription.updated", paused)

    assert response.status_code == 500
    assert (await my_subscription(client))["subscription"]["status"] == "active"
