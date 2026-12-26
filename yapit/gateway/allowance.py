"""The allowance month: which one a subscriber is in, and what the months before it left over.

A plan's limits are for a month, and Stripe's billing period is a month or a year, so a year is split into
allowance months, each with a UsagePeriod row of its own.

What an ended month left over goes into the subscription's rollover: within a billing period once the next month is
reached, and for the period's last month when its renewal is paid.
The latest row of a billing period says how far that has got: every month before it is settled.
"""

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta

from loguru import logger
from sqlalchemy import and_, func
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from yapit.gateway import clock
from yapit.gateway.domain_models import Plan, SubscriptionStatus, UsagePeriod, UserSubscription

# past_due: user keeps access during Stripe's dunning window.
ENTITLED_STATUSES = frozenset({SubscriptionStatus.active, SubscriptionStatus.trialing, SubscriptionStatus.past_due})

MAX_ROLLOVER_TOKENS = 10_000_000
MAX_ROLLOVER_VOICE_CHARS = 1_000_000


@dataclass(frozen=True)
class Month:
    start: datetime
    end: datetime


def allowance_months(period_start: datetime, period_end: datetime) -> list[Month]:
    """Split a billing period into months counted from its start.

    A remainder under half a month belongs to the last one: Stripe bills a subscription begun on the 31st from
    28 February to 31 March, which is one month.
    """
    starts = [period_start]
    while (following := _months_later(period_start, len(starts))) + timedelta(days=15) < period_end:
        starts.append(following)
    return [Month(start, end) for start, end in zip(starts, [*starts[1:], period_end])]


def _months_later(moment: datetime, months: int) -> datetime:
    years, month = divmod(moment.month - 1 + months, 12)
    year, month = moment.year + years, month + 1
    return moment.replace(year=year, month=month, day=min(moment.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True)
class Rollover:
    rollover_tokens: int
    rollover_voice_chars: int


@dataclass(frozen=True)
class Allowance:
    usage: UsagePeriod  # not in the database until something is recorded in the month
    ends: datetime
    rollover: Rollover


async def read_allowance(subscription: UserSubscription, db: AsyncSession) -> Allowance | None:
    """The month the subscriber is in, as if every month before it were settled; None without access.

    Writes nothing: a month nobody has written in yet is worked out again by each reader.
    """
    now = clock.now()
    # One statement, so that a month settled in between cannot show its row without its rollover.
    found = await db.exec(
        select(UserSubscription, UsagePeriod)
        .outerjoin(
            UsagePeriod,
            and_(
                col(UsagePeriod.user_id) == UserSubscription.user_id,
                col(UsagePeriod.period_start) >= UserSubscription.current_period_start,
                col(UsagePeriod.period_start) < UserSubscription.current_period_end,
                col(UsagePeriod.period_start) <= func.greatest(now, UserSubscription.current_period_start),
            ),
        )
        .where(UserSubscription.user_id == subscription.user_id)
        .order_by(col(UsagePeriod.period_start).desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    subscription, usage = found.one()
    if subscription.status not in ENTITLED_STATUSES:
        return None

    months = allowance_months(subscription.current_period_start, subscription.current_period_end)
    usage = usage or _unused_month(subscription, months[0])
    plan = await _plan_of(usage, subscription, db)
    rollover = _rollover_of(subscription)
    for month in months:
        if usage.period_start < month.start <= now:
            rollover = _carry_over(usage, plan, rollover)
            usage, plan = _unused_month(subscription, month), subscription.plan
    ends = next(month.end for month in months if month.end > usage.period_start)
    return Allowance(usage, ends, rollover)


async def settle(subscription: UserSubscription, db: AsyncSession) -> UsagePeriod | None:
    """Carry over every month that has ended and return the row of the one now open; None without access.

    Whoever changes a subscription's status, plan or billing period calls this first, while the old values still
    say what the ended months were worth. Locks the subscription for the rest of the transaction.
    """
    await db.flush()  # refresh discards changes that are still pending
    await db.refresh(subscription, with_for_update=True)
    allowance = await read_allowance(subscription, db)
    if allowance is None:
        return None
    _write_rollover(subscription, allowance.rollover)
    db.add(allowance.usage)
    await db.flush()
    return allowance.usage


async def carry_over_renewed_period(
    subscription: UserSubscription, period_start: datetime, period_end: datetime, db: AsyncSession
) -> None:
    """Carry over the last month of a billing period whose renewal was paid, once. The period must be settled."""
    last = (
        await db.exec(
            select(UsagePeriod)
            .where(
                UsagePeriod.user_id == subscription.user_id,
                UsagePeriod.period_start >= period_start,
                UsagePeriod.period_start < period_end,
            )
            .order_by(col(UsagePeriod.period_start).desc())
            .limit(1)
        )
    ).first()
    if last is None:
        last = _unused_month(subscription, allowance_months(period_start, period_end)[-1])
        db.add(last)
    if last.carried_by_renewal:
        return
    _write_rollover(subscription, _carry_over(last, await _plan_of(last, subscription, db), _rollover_of(subscription)))
    last.carried_by_renewal = True


def _unused_month(subscription: UserSubscription, month: Month) -> UsagePeriod:
    return UsagePeriod(
        user_id=subscription.user_id, plan_id=subscription.plan_id, period_start=month.start, period_end=month.end
    )


async def _plan_of(usage: UsagePeriod, subscription: UserSubscription, db: AsyncSession) -> Plan:
    """The plan that governed a month. Rows from before plan_id was recorded have none."""
    return await db.get_one(Plan, usage.plan_id) if usage.plan_id else subscription.plan


def _carry_over(usage: UsagePeriod, plan: Plan, rollover: Rollover) -> Rollover:
    return Rollover(
        _add_unused(rollover.rollover_tokens, plan.ocr_tokens, usage.ocr_tokens, MAX_ROLLOVER_TOKENS),
        _add_unused(
            rollover.rollover_voice_chars,
            plan.premium_voice_characters,
            usage.premium_voice_characters,
            MAX_ROLLOVER_VOICE_CHARS,
        ),
    )


def _add_unused(rollover: int, limit: int | None, used: int, cap: int) -> int:
    """A negative rollover is debt, which the unused allowance pays off first."""
    return min(rollover + max(0, limit - used), cap) if limit else rollover


def _rollover_of(subscription: UserSubscription) -> Rollover:
    return Rollover(subscription.rollover_tokens, subscription.rollover_voice_chars)


def _write_rollover(subscription: UserSubscription, rollover: Rollover) -> None:
    before = _rollover_of(subscription)
    if rollover == before:
        return
    subscription.rollover_tokens = rollover.rollover_tokens
    subscription.rollover_voice_chars = rollover.rollover_voice_chars
    logger.bind(user_id=subscription.user_id, old=str(before), new=str(rollover)).info("Unused allowance carried over")
