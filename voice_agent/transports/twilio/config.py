"""Twilio settings, read from the environment at call time (the Voice Agent's ``.env``, or the host app's).

Secret values are never printed or logged; ``repr`` hides them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class TwilioSettings:
    account_sid: str = ""
    auth_token: str = field(default="", repr=False)
    api_key_sid: str = ""
    api_key_secret: str = field(default="", repr=False)
    twiml_app_sid: str = ""
    phone_number: str = ""                     # E.164, empty until a number is bought
    test_numbers: tuple[str, ...] = ()         # phones "call me" may ring
    public_url: str = ""                       # https://<tunnel host>, no trailing slash
    dev_phone: bool = False                    # browser test token and "call me" (development only)

    @property
    def stream_url(self) -> str:
        return "wss://" + self.public_url.removeprefix("https://").removeprefix("http://") + "/voice/twilio/stream"

    @property
    def webhook_url(self) -> str:
        return self.public_url + "/voice/twilio"

    def missing(self, *names: str) -> list[str]:
        """The env variable names among ``names`` (attribute names) that are empty."""
        return [ENV_NAMES[name] for name in names if not getattr(self, name)]


ENV_NAMES = {
    "account_sid": "TWILIO_ACCOUNT_SID", "auth_token": "TWILIO_AUTH_TOKEN", "api_key_sid": "TWILIO_API_KEY_SID",
    "api_key_secret": "TWILIO_API_KEY_SECRET", "twiml_app_sid": "TWILIO_TWIML_APP_SID",
    "phone_number": "TWILIO_PHONE_NUMBER", "test_numbers": "TWILIO_TEST_NUMBERS", "public_url": "VOICE_PUBLIC_URL",
    "dev_phone": "TWILIO_DEV_PHONE",
}


def load_twilio_settings() -> TwilioSettings:
    def value(name: str) -> str:
        return os.getenv(ENV_NAMES[name], "").strip()

    numbers = tuple(number.strip().replace(" ", "") for number in value("test_numbers").split(",") if number.strip())
    return TwilioSettings(
        account_sid=value("account_sid"), auth_token=value("auth_token"), api_key_sid=value("api_key_sid"),
        api_key_secret=value("api_key_secret"), twiml_app_sid=value("twiml_app_sid"),
        phone_number=value("phone_number").replace(" ", ""), test_numbers=numbers,
        public_url=value("public_url").rstrip("/"), dev_phone=value("dev_phone").lower() in TRUE,
    )
