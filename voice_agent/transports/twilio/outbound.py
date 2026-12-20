"""Calls we place through Twilio, from ``TWILIO_PHONE_NUMBER``.

* "Call me" (development): rings a test phone; only numbers in ``TWILIO_TEST_NUMBERS``.
* Callback: rings the WhatsApp number of a customer who tapped "Call our AI agent". The
  number comes from Meta with the tap, never typed, so no list is needed; the guards (countries, retries, daily
  limit) are in ``live_call.Callbacks``. Twilio reports how the call ended to ``/voice/twilio/status``.

When the phone is answered Twilio asks ``/voice/twilio`` for TwiML, exactly like a call that comes in. The
outbound country must be allowed in the Twilio Console (Voice → Settings → Geo permissions).
"""

from __future__ import annotations

import httpx

from .config import TwilioSettings

API = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
STATUS_PATH = "/voice/twilio/status"
RING_SECONDS = 30  # a callback rings this long before Twilio gives up (no-answer)


class CallMeRefused(RuntimeError):
    """The call can't be placed; the message says why (never a secret)."""


def check_call_me(settings: TwilioSettings, to: str) -> str:
    """The number to ring, normalised, or ``CallMeRefused``."""
    missing = settings.missing("account_sid", "auth_token", "phone_number", "public_url")
    if missing:
        raise CallMeRefused("Not set yet: " + ", ".join(missing))
    number = to.strip().replace(" ", "")
    if number not in settings.test_numbers:
        raise CallMeRefused("That number is not in TWILIO_TEST_NUMBERS")
    return number


def _create_call(settings: TwilioSettings, data: dict[str, str], client: httpx.Client | None) -> str:
    """Asks Twilio to place a call; returns its SID."""
    owned = client is None
    client = client or httpx.Client(timeout=15)
    try:
        response = client.post(API.format(sid=settings.account_sid), auth=(settings.account_sid, settings.auth_token),
                               data=data)
    except httpx.HTTPError as error:
        raise CallMeRefused(f"Twilio could not be reached ({type(error).__name__})") from error
    finally:
        if owned:
            client.close()
    if response.status_code >= 300:
        detail = response.json().get("message", "") if "json" in response.headers.get("content-type", "") else ""
        raise CallMeRefused(f"Twilio refused the call (HTTP {response.status_code}) {detail}".strip())
    return str(response.json().get("sid", ""))


def call_me(settings: TwilioSettings, to: str, client: httpx.Client | None = None) -> str:
    """Asks Twilio to ring ``to``; returns the new call's SID."""
    number = check_call_me(settings, to)
    return _create_call(settings, {"To": number, "From": settings.phone_number, "Url": settings.webhook_url,
                                   "Method": "POST"}, client)


def place_callback(settings: TwilioSettings, to: str, max_seconds: int, detect_voicemail: bool = False,
                   client: httpx.Client | None = None) -> str:
    """rings a customer's WhatsApp number (E.164). Twilio hangs up after ``max_seconds`` and reports the
    end (answered or not) to ``/voice/twilio/status``. Returns the call's SID."""
    missing = settings.missing("account_sid", "auth_token", "phone_number", "public_url")
    if missing:
        raise CallMeRefused("Not set yet: " + ", ".join(missing))
    data = {"To": to, "From": settings.phone_number, "Url": settings.webhook_url, "Method": "POST",
            "StatusCallback": settings.public_url + STATUS_PATH, "StatusCallbackMethod": "POST",
            "Timeout": str(RING_SECONDS), "TimeLimit": str(max_seconds)}
    if detect_voicemail:
        data["MachineDetection"] = "Enable"
    return _create_call(settings, data, client)
