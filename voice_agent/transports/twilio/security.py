"""Who may start or join a Twilio call (standard library only, no ``twilio`` package).

- ``valid_signature``: Twilio signs every webhook with the Auth Token (``X-Twilio-Signature``).
- ``StreamTickets``: the TwiML hands the media stream a one-time ticket; the stream is refused without it.
- ``from_this_machine``: the browser token and "call me" answer only on the developer's own computer, never
  through the tunnel, so nobody else can spend the Twilio balance.
- ``voice_access_token``: the Twilio Voice SDK token for the browser test (a JWT signed with the API key secret).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
FORWARDING_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "ngrok-trace-id")


def signature(auth_token: str, url: str, params: Mapping[str, str]) -> str:
    """Twilio's request signature: HMAC-SHA1 over the URL followed by every POST field (sorted, name + value)."""
    data = url + "".join(name + params[name] for name in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def valid_signature(auth_token: str, url: str, params: Mapping[str, str], header: str | None) -> bool:
    return bool(auth_token and header) and hmac.compare_digest(signature(auth_token, url, params), header or "")


def from_this_machine(client_host: str | None, host_header: str | None, headers: Mapping[str, str]) -> bool:
    """True only for a request made on this computer (not one the tunnel forwarded)."""
    host = (host_header or "").rsplit(":", 1)[0].strip("[]").lower()
    return (client_host in LOCAL_HOSTS and host in LOCAL_HOSTS
            and not any(name in headers for name in FORWARDING_HEADERS))


def caller_key(auth_token: str, number: str) -> str:
    """A stable, non-reversible tag for a phone number (sessions and logs never hold the number)."""
    return hmac.new(("caller:" + auth_token).encode(), number.encode(), hashlib.sha256).hexdigest()[:12]


@dataclass(frozen=True)
class Ticket:
    session_id: str
    kind: str               # "browser" or "phone"
    expires: float
    link: str = ""          # browser call: the chat page's control connection (``/voice/twilio/page``)
    caller: str = ""        # phone call: the caller's number, digits only (memory only)


class StreamTickets:
    """One-time tickets from the TwiML webhook to the media stream (valid ``ttl`` seconds, used once)."""

    def __init__(self, ttl: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl, self.clock = ttl, clock
        self._tickets: dict[str, Ticket] = {}

    def issue(self, session_id: str, kind: str, link: str = "", caller: str = "") -> str:
        now = self.clock()
        self._tickets = {key: t for key, t in self._tickets.items() if t.expires > now}
        key = secrets.token_urlsafe(24)
        self._tickets[key] = Ticket(session_id, kind, now + self.ttl, link, caller)
        return key

    def redeem(self, key: str | None) -> Ticket | None:
        ticket = self._tickets.pop(key or "", None)
        return ticket if ticket and ticket.expires > self.clock() else None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def voice_access_token(account_sid: str, api_key_sid: str, api_key_secret: str, twiml_app_sid: str,
                       identity: str, ttl: int = 600, now: float | None = None) -> str:
    """A Twilio access token with an outgoing Voice grant for the TwiML App (browser calls only, no incoming)."""
    issued = int(time.time() if now is None else now)
    header = {"alg": "HS256", "typ": "JWT", "cty": "twilio-fpa;v=1"}
    payload: dict[str, Any] = {
        "jti": f"{api_key_sid}-{issued}", "iss": api_key_sid, "sub": account_sid, "iat": issued,
        "nbf": issued, "exp": issued + ttl,
        "grants": {"identity": identity, "voice": {"incoming": {"allow": False},
                                                   "outgoing": {"application_sid": twiml_app_sid}}},
    }
    signing_input = ".".join(_b64(json.dumps(part, separators=(",", ":")).encode()) for part in (header, payload))
    digest = hmac.new(api_key_secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64(digest)}"
