"""Alerts by email to whoever runs this server (OPS_ALERT_EMAIL), for outages only they can end."""

import html

from loguru import logger
from redis.asyncio import Redis

from yapit.gateway.auth.mailer import Email, MailDeliveryError, Mailer

OPS_ALERT_COOLDOWN_S = 3600


async def send_ops_alert(redis: Redis, mailer: Mailer, to: str, key: str, subject: str, text: str) -> None:
    """Email the operator, at most once an hour per key.

    Every request that hits the outage calls this; the first one of the hour sends
    the mail and the rest return, so an outage pages once instead of once per page.
    """
    if not to:
        return
    if not await redis.set(f"ops_alert:{key}", b"1", nx=True, ex=OPS_ALERT_COOLDOWN_S):
        return
    try:
        await mailer.send(Email(to=to, subject=subject, text=text, html=f"<p>{html.escape(text)}</p>"))
    except MailDeliveryError as e:
        logger.error(f"Ops alert {key!r} not delivered: {e}")


async def alert_ai_out_of_credit(redis: Redis, mailer: Mailer, to: str, processor: str) -> None:
    await send_ops_alert(
        redis,
        mailer,
        to,
        key="ai-out-of-credit",
        subject=f"yapit: AI Transform is down, {processor} is out of credit",
        text=(
            f"The {processor} API answered HTTP 402: the account has no credit left. "
            "Every AI Transform upload fails until it is topped up "
            "(Gemini: https://aistudio.google.com/billing, Buy credits). "
            "This alert repeats at most once an hour while uploads keep failing."
        ),
    )
