"""The Twilio endpoints, mounted on the main app (port 8765, behind the same tunnel as WhatsApp).

    POST /voice/twilio           TwiML for every call: the TwiML App (browser test) and the phone number
    WS   /voice/twilio/stream    the call's audio (Twilio Media Streams)
    GET  /voice/twilio/token     Voice SDK token and link id for the chat page's Twilio button (dev, this computer only)
    WS   /voice/twilio/page      the chat page's side of a Twilio call: the same listen / heard / speak messages as
                                 the Voice Live call (dev, this computer only)
    POST /voice/twilio/call-me   Twilio rings a test phone (dev, this computer only; needs a number)
    POST /voice/twilio/status    how a callback ended: answered and hung up, busy, no answer, failed

The call code (``media_stream``: Voice Live, numpy) is imported when the first call arrives, not when the app
starts, so the app starts as before and reads no voice settings until a call needs them.
"""

from __future__ import annotations

import asyncio
import secrets
from typing import TYPE_CHECKING, Any
from xml.sax.saxutils import quoteattr

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .config import TwilioSettings, load_twilio_settings
from .outbound import CallMeRefused, call_me
from .security import (
    StreamTickets,
    caller_key,
    from_this_machine,
    valid_signature,
    voice_access_token,
)

if TYPE_CHECKING:
    from .media_stream import PhoneLine


class CallMeRequest(BaseModel):
    to: str = Field(..., min_length=4, max_length=20)


def twiml(stream_url: str, ticket: str) -> str:
    """Connect the call to our media stream; the one-time ticket travels as a stream parameter. When we close
    the stream (the order is confirmed and the goodbye said), Twilio goes on to ``<Hangup/>``."""
    return ('<?xml version="1.0" encoding="UTF-8"?><Response><Connect>'
            f'<Stream url={quoteattr(stream_url)}><Parameter name="ticket" value={quoteattr(ticket)}/></Stream>'
            "</Connect><Hangup/></Response>")


HANG_UP = '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'


def answered_by_machine(form: dict[str, str]) -> bool:
    """Twilio's answering-machine detection (only when the callback asked for it)."""
    answered = form.get("AnsweredBy", "")
    return answered.startswith("machine") or answered == "fax"


def session_for(settings: TwilioSettings, form: dict[str, str]) -> tuple[str, str, str]:
    """(Menu Agent session id, kind, the customer's number as digits). A new session per call; the number is
    kept in memory for the call only (to find the customer's WhatsApp chat)."""
    caller = form.get("From", "")
    if caller.startswith("client:"):
        return f"twilio-browser-{secrets.token_hex(8)}", "browser", ""
    number = form.get("To", "") if form.get("Direction", "").startswith("outbound") else caller
    digits = "".join(ch for ch in number if ch.isdigit())
    return f"phone-{caller_key(settings.auth_token, number)}-{secrets.token_hex(4)}", "phone", digits


def create_router(line: PhoneLine | None = None, tickets: StreamTickets | None = None,
                  load=load_twilio_settings, agents: Any = None) -> APIRouter:
    """``agents``: makes the Menu Agent for a phone call (``live_call.CallAgents``); without it a call
    talks to ``/chat`` over HTTP as before."""
    router = APIRouter(prefix="/voice/twilio")
    lines: list[PhoneLine] = [line] if line else []  # made on the first call
    tickets = tickets or StreamTickets()
    pages: dict[str, Any] = {}                         # link id → the chat page waiting for its Twilio call

    def dev_only(request: Request) -> TwilioSettings:
        settings = load()
        client = request.client.host if request.client else None
        if not settings.dev_phone or not from_this_machine(client, request.headers.get("host"), request.headers):
            raise HTTPException(status_code=404)
        return settings

    @router.post("")
    async def incoming(request: Request) -> Response:
        settings = load()
        if settings.missing("auth_token", "public_url"):
            raise HTTPException(status_code=503, detail="Twilio is not configured")
        form = {name: str(value) for name, value in (await request.form()).items()}
        url = settings.public_url + request.url.path + (f"?{request.url.query}" if request.url.query else "")
        if not valid_signature(settings.auth_token, url, form, request.headers.get("x-twilio-signature")):
            raise HTTPException(status_code=403)
        session_id, kind, caller = session_for(settings, form)
        if kind == "phone" and answered_by_machine(form) and agents is not None \
                and await asyncio.to_thread(agents.callback_voicemail, caller):
            return Response(HANG_UP, media_type="application/xml")  # the chat says so and offers again
        link = form.get("link", "") if kind == "browser" else ""   # set by the chat page (device.connect params)
        return Response(twiml(settings.stream_url, tickets.issue(session_id, kind, link, caller)),
                        media_type="application/xml")

    @router.post("/status")
    async def status(request: Request) -> Response:
        """Twilio's report when a callback ends (signed like every Twilio webhook)."""
        settings = load()
        if settings.missing("auth_token", "public_url"):
            raise HTTPException(status_code=503, detail="Twilio is not configured")
        form = {name: str(value) for name, value in (await request.form()).items()}
        if not valid_signature(settings.auth_token, settings.public_url + request.url.path, form,
                               request.headers.get("x-twilio-signature")):
            raise HTTPException(status_code=403)
        if agents is not None:
            await asyncio.to_thread(agents.callback_status, form.get("CallSid", ""), form.get("CallStatus", ""))
        return Response(status_code=204)

    @router.websocket("/stream")
    async def stream(ws: WebSocket) -> None:
        from .media_stream import PhoneLine, serve_websocket

        if not lines:
            lines.append(PhoneLine(agents=agents))
        await serve_websocket(ws, lines[0], tickets, pages)

    @router.websocket("/page")
    async def page(ws: WebSocket) -> None:
        settings = load()
        client = ws.client.host if ws.client else None
        link = ws.query_params.get("link", "")
        if (not settings.dev_phone or len(link) < 16 or link in pages
                or not from_this_machine(client, ws.headers.get("host"), ws.headers)):
            await ws.close(code=1008)
            return
        from .media_stream import serve_page

        await serve_page(ws, link, pages)

    @router.get("/token")
    def token(request: Request) -> dict[str, object]:
        settings = dev_only(request)
        missing = settings.missing("account_sid", "api_key_sid", "api_key_secret", "twiml_app_sid", "public_url")
        if missing:
            raise HTTPException(status_code=503, detail="Not set yet: " + ", ".join(missing))
        ttl = 600
        return {"token": voice_access_token(settings.account_sid, settings.api_key_sid, settings.api_key_secret,
                                            settings.twiml_app_sid, f"dev-browser-{secrets.token_hex(4)}", ttl),
                "ttl": ttl, "link": secrets.token_urlsafe(18)}

    @router.post("/call-me")
    async def ring(request: Request, body: CallMeRequest) -> dict[str, str]:
        settings = dev_only(request)
        try:
            return {"call_sid": await asyncio.to_thread(call_me, settings, body.to)}
        except CallMeRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    return router
