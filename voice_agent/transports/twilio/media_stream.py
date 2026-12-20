"""One Twilio call ↔ one Voice Live call (``session/call.py``, relay mode: the Menu Agent decides every answer).

Twilio Media Streams (JSON over a WebSocket; audio is μ-law 8 kHz, base64):
    Twilio → us: connected · start (streamSid, customParameters.ticket) · media (caller audio) · mark · stop
    us → Twilio: media (agent audio) · mark (tells us when that audio has been played) · clear (stop playback)

Two kinds of call:

- **Chat page (Twilio button):** Twilio only carries the audio. The page keeps the Voice Live call's
  logic: it talks to ``/chat`` itself (chat, cards and order panel update) and to ``/voice/twilio/page`` with the
  same listen / heard / speak messages; the server runs the same ``WebBridge`` as the Voice Live call
  (``transports/browser.py``). "spoken" reaches the page once Twilio has played the audio.
- **Phone (no chat page):** the server runs the whole loop, as the terminal call does: caller audio → Voice Live
  → Menu Agent ``/chat`` → reply → Voice Live voice → caller.

Every call is saved under ``data/voice_runs/`` (recordings, turns.jsonl, review.html) like the browser call.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from ...session.audio import RATE
from ...session.call import Turn, VoiceLiveCall
from ...session.config import RUNS_DIR, Settings, load_settings
from ...session.connection import connect
from ...session.shared import MenuAgentClient, RunRecorder, to_wav
from ...session.voice_call import show, summary
from ..browser import WebBridge
from .audio import FACTOR, live_to_phone, phone_to_live
from .security import StreamTickets

# The same opening line as the chat page (frontend/app.js initialMessage): the agent speaks first on a phone.
OPENING = "Hello, this is the catering ordering line. I can help you order a menu for your event. What's the occasion?"
_GROUP = 2 * FACTOR            # bytes of PCM16 24 kHz that make one 8 kHz sample
_PHONE_BYTES_PER_MS = 8        # μ-law 8 kHz
HANG_UP_PAUSE = 1.0            # seconds of quiet after the goodbye before the agent hangs up
HUNG_UP = "order confirmed: the agent hung up"


class PhoneSpeaker:
    """The call's speaker on a phone line: ``feed``/``clear``/``pending_ms``, as ``VoiceLiveCall`` expects.

    Twilio plays our audio as it arrives. After each chunk a ``mark`` carries the total sent so far; Twilio sends
    it back once that audio has been heard, so sent minus heard is what is still playing.
    """

    def __init__(self, post: Callable[[dict[str, Any]], None]) -> None:
        self.post = post
        self.stream_sid = ""
        self._rest = b""
        self._sent_ms = 0.0
        self._played_ms = 0.0
        self._marks = 0

    def feed(self, pcm: bytes) -> None:
        data = self._rest + pcm
        usable = len(data) - len(data) % _GROUP
        self._rest = data[usable:]
        ulaw = live_to_phone(data[:usable])
        if not ulaw:
            return
        self._sent_ms += len(ulaw) / _PHONE_BYTES_PER_MS
        self._marks += 1
        self.post({"event": "media", "streamSid": self.stream_sid,
                   "media": {"payload": base64.b64encode(ulaw).decode("ascii")}})
        self.post({"event": "mark", "streamSid": self.stream_sid,
                   "mark": {"name": f"{self._marks}:{round(self._sent_ms)}"}})

    def played(self, name: str) -> None:
        """Twilio has played everything up to this mark."""
        with contextlib.suppress(ValueError, IndexError):
            self._played_ms = max(self._played_ms, float(name.split(":")[1]))

    def clear(self) -> None:
        self._rest = b""
        self._played_ms = self._sent_ms
        self.post({"event": "clear", "streamSid": self.stream_sid})

    def pending_ms(self) -> int:
        return max(0, round(self._sent_ms - self._played_ms))


class PageLink:
    """The chat page's control connection for one Twilio call: messages in (``inbox``) and out (``post``)."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.outbox: asyncio.Queue = asyncio.Queue()
        self.closed = asyncio.Event()

    def post(self, message: dict[str, Any] | None) -> None:
        """A message for the page; ``None`` closes the page's connection."""
        self.outbox.put_nowait(message)


async def serve_page(ws: Any, link: str, pages: dict[str, Any]) -> None:
    """The page's side of a Twilio call (``/voice/twilio/page``), until the page or the call ends."""
    await ws.accept()
    page = PageLink()
    pages[link] = page

    async def writer() -> None:
        while (message := await page.outbox.get()) is not None:
            await ws.send_text(json.dumps(message))
        await ws.close()

    sender = asyncio.create_task(writer())
    try:
        async for raw in ws.iter_text():
            page.inbox.put_nowait(json.loads(raw))
    except Exception:  # noqa: BLE001, S110 - the page went away
        pass
    finally:
        page.closed.set()
        pages.pop(link, None)
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(sender, timeout=1)
        sender.cancel()


def _relay_settings() -> Settings:
    return dataclasses.replace(load_settings(), mode="relay")


@dataclasses.dataclass
class PhoneLine:
    """What a phone call needs; tests swap these for fakes."""

    voice_settings: Callable[[], Settings] = _relay_settings
    connect: Callable[[Settings], Any] = connect
    agent: Callable[[str, str], Any] = lambda url, session_id: MenuAgentClient(url, session_id=session_id)
    runs_dir: Path = RUNS_DIR
    opening: str = OPENING
    agents: Any = None  # ``live_call.CallAgents``; a call then runs in this process, linked to WhatsApp

    async def serve(self, messages: AsyncIterator[dict[str, Any]], post: Callable[[dict[str, Any]], None],
                    tickets: StreamTickets, pages: dict[str, Any] | None = None) -> str:
        """Runs one call from Twilio's stream messages; returns how it ended (for the log)."""
        start = None
        async for message in messages:
            if message.get("event") == "start":
                start = message.get("start") or {}
                break
            if message.get("event") == "stop":
                return "stopped before start"
        if start is None:
            return "closed before start"
        ticket = tickets.redeem((start.get("customParameters") or {}).get("ticket"))
        if ticket is None:
            return "refused: no valid ticket"
        if ticket.link:
            page = (pages or {}).get(ticket.link)
            if page is None:
                return "refused: the chat page is not connected"
            return await self._page_call(messages, post, start, ticket.kind, page)
        settings = self.voice_settings()
        speaker = PhoneSpeaker(post)
        speaker.stream_sid = str(start.get("streamSid") or "")
        live = await self.connect(settings)
        turns: list[Turn] = []
        recorder: RunRecorder | None = None

        def on_turn(turn: Turn) -> None:
            nonlocal recorder
            if recorder is None:
                recorder = RunRecorder(ticket.session_id, root=self.runs_dir)
            if turn.customer_audio:
                recorder.save_audio(turn.turn, "customer", to_wav(turn.customer_audio, RATE))
            recorder.save_audio(turn.turn, "agent", to_wav(bytes(turn.agent_audio), RATE))
            recorder.log_turn(turn.record(f"twilio-{ticket.kind}", settings.language))
            turns.append(turn)
            show(turn)

        agent = (self.agents.for_call(ticket.session_id, ticket.caller) if self.agents is not None
                 else self.agent(settings.agent_url, ticket.session_id))
        call = VoiceLiveCall(settings, agent, live, speaker, filler_after_ms=settings.filler_after_ms,
                             on_turn=on_turn)
        receiver = asyncio.create_task(call.receive())
        ended = "caller hung up"
        hang_up_at: float | None = None
        clock = asyncio.get_running_loop().time
        try:
            await call.start()
            await asyncio.wait_for(call.ready.wait(), timeout=15)
            print(f"\n☎  Twilio {ticket.kind} call started")
            opening = (await asyncio.to_thread(agent.start, asyncio.get_running_loop(), call.say)
                       if self.agents is not None else self.opening)
            await call.greet(opening)
            async for message in messages:
                event = message.get("event")
                if event == "media":
                    payload = (message.get("media") or {}).get("payload") or ""
                    await call.send_mic(phone_to_live(base64.b64decode(payload)))
                elif event == "mark":
                    speaker.played(str((message.get("mark") or {}).get("name") or ""))
                elif event == "stop":
                    break
                if receiver.done():
                    ended = "Voice Live closed the connection"
                    break
                # once the order is confirmed and the goodbye has been heard, the agent
                # ends the call; the caller doesn't have to. Closing the stream ends it (TwiML: <Hangup/>).
                if not call.goodbye_heard():
                    hang_up_at = None
                elif hang_up_at is None:
                    hang_up_at = clock() + HANG_UP_PAUSE
                elif clock() >= hang_up_at:
                    ended = HUNG_UP
                    break
        except TimeoutError:
            ended = "Voice Live did not confirm the session"
        finally:
            receiver.cancel()
            if self.agents is not None:
                agent.close()
            with contextlib.suppress(Exception):
                await live.close()
            if recorder is not None:
                print(f"\nListen: {recorder.finish()}")
            summary(turns)
        return ended


    async def _page_call(self, messages: AsyncIterator[dict[str, Any]], post: Callable[[dict[str, Any]], None],
                         start: dict[str, Any], kind: str, page: PageLink) -> str:
        """A Twilio call from the chat page: the same ``WebBridge`` as the Voice Live call, audio through Twilio."""
        settings = self.voice_settings()
        speaker = PhoneSpeaker(post)
        speaker.stream_sid = str(start.get("streamSid") or "")
        live = await self.connect(settings)
        turns: list[Turn] = []
        recorder: RunRecorder | None = None
        spoken: asyncio.Queue = asyncio.Queue()   # "spoken" in order, each once Twilio has played the audio

        def to_page(item: Any) -> None:
            if isinstance(item, bytes):
                speaker.feed(item)
            elif item.get("type") == "spoken":
                spoken.put_nowait(item)
            else:
                page.post(item)

        def on_turn(turn: Turn) -> None:
            nonlocal recorder
            if recorder is None:
                recorder = RunRecorder(bridge.session or "twilio-page", root=self.runs_dir)
            if turn.customer_audio:
                recorder.save_audio(turn.turn, "customer", to_wav(turn.customer_audio, RATE))
            recorder.save_audio(turn.turn, "agent", to_wav(bytes(turn.agent_audio), RATE))
            recorder.log_turn(turn.record(f"twilio-{kind}", settings.language))
            turns.append(turn)
            show(turn)

        bridge = WebBridge(settings, live, to_page, on_turn=on_turn)

        async def from_live() -> None:
            async for raw in live:
                await bridge.handle(json.loads(raw))

        async def from_page() -> None:
            while True:
                event = await page.inbox.get()
                if event.get("type") == "cancel":   # a click or typed message stops the voice on the line too
                    speaker.clear()
                await bridge.page_event(event)

        async def when_played() -> None:
            while True:
                item = await spoken.get()
                while speaker.pending_ms():
                    await asyncio.sleep(0.05)
                await asyncio.sleep(settings.echo_tail_ms / 1000)
                page.post(item)

        tasks = [asyncio.create_task(from_live())]
        ended = "caller hung up"
        try:
            await bridge.start()
            await asyncio.wait_for(bridge.ready.wait(), timeout=15)
            tasks += [asyncio.create_task(from_page()), asyncio.create_task(when_played())]
            page.post(bridge.hello())
            print("\n☎  Twilio call from the chat page started")
            async for message in messages:
                event = message.get("event")
                if event == "media":
                    payload = (message.get("media") or {}).get("payload") or ""
                    await bridge.page_audio(phone_to_live(base64.b64decode(payload)))
                elif event == "mark":
                    speaker.played(str((message.get("mark") or {}).get("name") or ""))
                elif event == "stop":
                    break
                if page.closed.is_set():
                    ended = "the page ended the call"
                    break
                if tasks[0].done():
                    ended = "Voice Live closed the connection"
                    break
        except TimeoutError:
            ended = "Voice Live did not confirm the session"
            page.post({"type": "error", "message": ended})
        finally:
            for task in tasks:
                task.cancel()
            with contextlib.suppress(Exception):
                await live.close()
            page.post(None)
            if recorder is not None:
                print(f"\nListen: {recorder.finish()}")
            summary(turns)
        return ended


async def serve_websocket(ws: Any, line: PhoneLine, tickets: StreamTickets,
                          pages: dict[str, Any] | None = None) -> None:
    """The FastAPI WebSocket for one Twilio media stream; one writer keeps audio and marks in order."""
    await ws.accept()
    outbox: asyncio.Queue = asyncio.Queue()

    async def writer() -> None:
        while True:
            await ws.send_text(json.dumps(await outbox.get()))

    async def messages() -> AsyncIterator[dict[str, Any]]:
        async for raw in ws.iter_text():
            yield json.loads(raw)

    sender = asyncio.create_task(writer())
    try:
        ended = await line.serve(messages(), outbox.put_nowait, tickets, pages)
    except Exception as error:  # noqa: BLE001 - logged by type; secrets and numbers never are
        ended = f"error: {type(error).__name__}"
    finally:
        sender.cancel()
    print(f"☎  Twilio call ended ({ended})")
    with contextlib.suppress(Exception):
        await ws.close()
