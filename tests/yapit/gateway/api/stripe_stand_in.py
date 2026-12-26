"""Stripe as the gateway meets it: an API answered in memory, and the events it signs and posts."""

import hashlib
import hmac
import json
import time
from datetime import datetime
from urllib.parse import parse_qsl, urlsplit

import httpx
import stripe

WEBHOOK_SECRET = "whsec_test"


class StripeApi(stripe.HTTPClient):
    """Answers the calls the gateway makes; `requests` keeps each as (method, path, form)."""

    name = "in memory"

    def __init__(self) -> None:
        super().__init__()
        self.subscriptions: dict[str, dict] = {}
        self.requests: list[tuple[str, str, dict]] = []
        self.down = False
        self.client = stripe.StripeClient("sk_test", http_client=self)

    async def request_async(self, method, url, headers, post_data=None):
        path = urlsplit(url).path
        self.requests.append((method, path, dict(parse_qsl(post_data or ""))))
        status, answer = self._answer(method, path)
        return json.dumps(answer), status, {}

    def _answer(self, method: str, path: str) -> tuple[int, dict]:
        if self.down:
            return 500, _error("api_error", "Stripe is down")
        if path == "/v1/billing_portal/sessions":
            return 200, {"object": "billing_portal.session", "url": "https://portal.test/p"}
        subscription = self.subscriptions.get(path.removeprefix("/v1/subscriptions/"))
        if subscription is None:
            return 404, _error("invalid_request_error", f"No such subscription: '{path}'")
        if method == "delete":
            subscription["status"] = "canceled"
        return 200, subscription


def _error(type: str, message: str) -> dict:
    return {"error": {"type": type, "message": message}}


def subscription(
    id: str,
    *,
    price: str | None,
    start: datetime,
    end: datetime,
    status: str = "active",
    customer: str | None = "cus_1",
    schedule: str | None = None,
    **metadata: str,
) -> dict:
    return {
        "object": "subscription",
        "id": id,
        "status": status,
        "metadata": metadata,
        "customer": customer,
        "schedule": schedule,
        "cancel_at_period_end": False,
        "cancel_at": None,
        "canceled_at": None,
        "items": {
            "object": "list",
            "data": [
                {
                    "object": "subscription_item",
                    "current_period_start": int(start.timestamp()),
                    "current_period_end": int(end.timestamp()),
                    "price": {"object": "price", "id": price} if price else None,
                }
            ],
        },
    }


def invoice_line(start: datetime, end: datetime, *, proration: bool = False) -> dict:
    return {
        "object": "line_item",
        "period": {"start": int(start.timestamp()), "end": int(end.timestamp())},
        "parent": {
            "type": "subscription_item_details",
            "subscription_item_details": {"proration": proration},
        },
    }


def invoice(
    id: str, subscription_id: str | None, *, reason: str, start: datetime, end: datetime, lines: list[dict]
) -> dict:
    """An invoice billing the cycle that ended: `start` and `end` are that cycle's, `lines` carry the next one's."""
    return {
        "object": "invoice",
        "id": id,
        "billing_reason": reason,
        "parent": {"subscription_details": {"subscription": subscription_id}} if subscription_id else None,
        "period_start": int(start.timestamp()),
        "period_end": int(end.timestamp()),
        "lines": {"object": "list", "data": lines},
    }


async def deliver(client: httpx.AsyncClient, event_type: str, data: dict) -> httpx.Response:
    """Post an event to the webhook, signed as Stripe signs it."""
    payload = json.dumps({"object": "event", "id": "evt_1", "type": event_type, "data": {"object": data}})
    sent_at = int(time.time())
    signature = hmac.new(WEBHOOK_SECRET.encode(), f"{sent_at}.{payload}".encode(), hashlib.sha256).hexdigest()
    return await client.post(
        "/v1/billing/webhook", content=payload, headers={"stripe-signature": f"t={sent_at},v1={signature}"}
    )
