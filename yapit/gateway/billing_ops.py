"""Shared billing business logic.

Used by both the webhook handlers (api/v1/billing.py) and the reconciliation loop (billing_sync.py).
"""

from sqlmodel.ext.asyncio.session import AsyncSession

from yapit.gateway.allowance import settle
from yapit.gateway.domain_models import (
    Plan,
    UserSubscription,
    tier_rank,
)


async def apply_plan_change(
    subscription: UserSubscription,
    new_plan: Plan,
    db: AsyncSession,
    log,
) -> None:
    """Update the plan of the subscription and of its current allowance month, and track highest tier.

    Caller must ensure new_plan.id != subscription.plan_id before calling.
    Mutates subscription in-place; caller is responsible for committing.
    """
    month = await settle(subscription, db)
    old_tier = subscription.plan.tier
    assert new_plan.id is not None

    subscription.plan_id = new_plan.id
    if month:
        month.plan_id = new_plan.id
    if tier_rank(new_plan.tier) > tier_rank(subscription.highest_tier_subscribed):
        subscription.highest_tier_subscribed = new_plan.tier
    log.bind(old_tier=old_tier, new_tier=new_plan.tier).info("Plan changed")
