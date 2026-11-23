"""Tell Meta when a brand-new number actually texts TanyaTalk (Conversions API "Lead").

The site's StartIMessage event only counts taps on "Text TanyaTalk"; many people never hit send.
This reports the real thing, so ads can be judged (and later optimized) on conversations.

Off unless META_PIXEL_ID and META_CAPI_TOKEN are set. META_TEST_EVENT_CODE (optional) sends events
to Events Manager -> Test events instead of counting them. The token is never logged.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time

import httpx

logger = logging.getLogger(__name__)

GRAPH_URL = "https://graph.facebook.com/v21.0"


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _config() -> tuple[str, str, str]:
    return (
        os.getenv("META_PIXEL_ID", "").strip(),
        os.getenv("META_CAPI_TOKEN", "").strip(),
        os.getenv("META_TEST_EVENT_CODE", "").strip(),
    )


def enabled() -> bool:
    pixel_id, token, _ = _config()
    return bool(pixel_id and token)


def phone_digits(phone: str) -> str:
    """Meta wants the phone as digits with country code, no '+' (US 10-digit gets a leading 1)."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        digits = "1" + digits
    return digits


def build_lead_event(phone: str, phone_hash: str, now: float | None = None) -> dict:
    digits = phone_digits(phone)
    user_data: dict = {"ph": [_sha256(digits)]}
    if len(digits) == 11 and digits.startswith("1"):
        user_data["country"] = [_sha256("us")]
    return {
        "event_name": "Lead",
        "event_time": int(now if now is not None else time.time()),
        # Same id for the same number, so a retry can never count twice on Meta's side.
        "event_id": f"lead-{phone_hash[:32]}",
        "action_source": "other",
        "user_data": user_data,
        "custom_data": {"lead_source": "imessage_text"},
    }


async def send_lead(phone: str, phone_hash: str, *, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """POST one Lead event. Returns True when Meta accepted it. Never raises."""
    pixel_id, token, test_code = _config()
    if not (pixel_id and token):
        return False
    # Token goes in the body, not the URL, so no request log can ever capture it.
    payload: dict = {"data": [build_lead_event(phone, phone_hash)], "access_token": token}
    if test_code:
        payload["test_event_code"] = test_code
    try:
        async with httpx.AsyncClient(timeout=10, transport=transport) as client:
            r = await client.post(f"{GRAPH_URL}/{pixel_id}/events", json=payload)
        if r.status_code == 200:
            logger.info(
                "Meta Lead sent for new texter %s%s: %s",
                phone_hash[:12],
                " (test event)" if test_code else "",
                r.text[:200],
            )
            return True
        logger.warning("Meta Lead rejected for %s: HTTP %s %s", phone_hash[:12], r.status_code, r.text[:300])
    except Exception as exc:
        logger.warning("Meta Lead failed for %s: %s", phone_hash[:12], type(exc).__name__)
    return False
