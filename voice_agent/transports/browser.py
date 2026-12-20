"""Voice Live for the web chat page: one browser call ↔ one Voice Live session (relay, TTS only).

The page keeps talking to the Menu Agent itself (``/chat``, same session, cards, forms and the order panel);
this bridge only hears and speaks. It answers the page's voice protocol (``frontend/voice.js``):

Browser → bridge: binary PCM16 24 kHz mono blocks while a turn is open, and JSON
    {"type": "listen", "turn": n, "stage": ..., "session": ...}   open customer turn n (stage: question asked)
    {"type": "stop"}                                              close it now (muted, hung up, typed)
    {"type": "speak", "text": ..., "stage": ...}                  say an agent reply
    {"type": "filler"}                                            say the next filler
    {"type": "cancel"}                                            stop the reply being spoken (a click or typed message)
Bridge → browser: binary PCM16 24 kHz audio, and JSON
    {"type": "ready", "approach": ..., "filler_after_ms": ...} · {"type": "partial", "turn", "text"}
    {"type": "heard", "turn", "status", "text", "sent", "speech_ms", "quiet_mic"}
    {"type": "spoken", "kind": "reply" | "filler"} · {"type": "error", "message"}

A turn is collected as in the terminal call (``call.py``): Voice Live's semantic end of turn, utterances that
sound unfinished wait ``continue_ms`` for the rest, a hesitation alone is not sent. The page only opens a turn
once the agent's voice has finished playing, so the agent never hears itself.
"""

from __future__ import annotations

import asyncio
import base64
import itertools
import json
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from ..session import protocol
from ..session.audio import BYTES_PER_MS
from ..session.call import Turn, _ms, call_phrases, says_something, sounds_unfinished
from ..session.config import Settings
from ..session.shared import FILLERS, for_agent, to_spoken

APPROACH = "Approach 3: Voice Live API"


class WebBridge:
    def __init__(self, settings: Settings, live: Any, post: Callable[[Any], None], *,
                 on_turn: Callable[[Turn], None] = lambda _turn: None, clock: Callable[[], float] = time.monotonic):
        self.settings, self.live, self.post, self.on_turn, self.clock = settings, live, post, on_turn, clock
        self.ready = asyncio.Event()
        self.phrases = call_phrases()
        self.session = ""                        # the Menu Agent session the page talks to
        self.audio = bytearray()                 # everything sent to Voice Live this call
        self._turn = 0                           # the page's open turn (0: not listening)
        self._stage: str | None = None
        self._speech: tuple[int, int] = (0, 0)
        self._stopped_at = 0.0
        self._partial = ""
        self._user_speaking = False
        self._pending: Turn | None = None
        self._pending_start = 0
        self._dispatch: asyncio.Task | None = None
        self._last: Turn | None = None           # the last heard turn, waiting for its reply
        self._turns = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._requested: deque[tuple[str, Turn | None]] = deque()
        self._request_ids: deque[str] = deque()
        self._sent = 0
        self._responses: dict[str, tuple[str, Turn | None]] = {}
        self._active = ""                        # the response being spoken (cancelled on a click)
        self._fillers = itertools.cycle(FILLERS)
        self._tasks: set[asyncio.Task] = set()

    async def send(self, event: dict[str, Any]) -> None:
        await self.live.send(json.dumps(event))

    async def start(self) -> None:
        await self.send(protocol.session_update(self.settings, self.phrases))

    def hello(self) -> dict[str, Any]:
        return {"type": "ready", "approach": APPROACH, "filler_after_ms": self.settings.filler_after_ms}

    # --- the page -----------------------------------------------------------------------------------

    async def page_audio(self, pcm: bytes) -> None:
        if not self._turn:
            return
        self.audio.extend(pcm)
        await self.send(protocol.append_audio(pcm))

    async def page_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "listen":
            await self._close_turn()
            self._turn = int(event.get("turn") or 0)
            self._stage = event.get("stage")
            self.session = event.get("session") or self.session
        elif kind == "stop":
            await self._close_turn()
        elif kind == "cancel":  # a click mid-reply; the next reply must not wait for this one
            if self._active:
                await self.send({"type": "response.cancel", "response_id": self._active})
        elif kind == "speak" and event.get("text"):
            turn = self._last if self._last and not self._last.reply else None
            text = to_spoken(event["text"]) or event["text"]
            if turn:
                turn.reply, turn.spoken, turn.stage = event["text"], text, event.get("stage")
                now = self.clock()
                turn.agent_ms = _ms(now - turn.reply_sent_at) if turn.reply_sent_at else 0  # incl. the page
                turn.reply_sent_at = now
            self._spawn(self._respond(protocol.say(text), "reply", turn))
        elif kind == "filler":
            turn = self._last if self._last and not self._last.reply else None
            filler = next(self._fillers)
            if turn:
                turn.filler = filler
            self._spawn(self._respond(protocol.say(filler), "filler", turn))

    async def _close_turn(self) -> None:
        if self._dispatch:
            self._dispatch.cancel()
            self._dispatch = None
        was_open, self._turn, self._pending, self._user_speaking = self._turn, 0, None, False
        if was_open:
            await self.send(protocol.close_utterance())

    # --- Voice Live ---------------------------------------------------------------------------------

    async def handle(self, event: dict[str, Any]) -> None:
        kind = event.get("type", "")
        if kind == "session.updated":
            self.ready.set()
        elif kind == "input_audio_buffer.speech_started":
            self._user_speaking = True
            if self._dispatch:
                self._dispatch.cancel()
                self._dispatch = None
            self._speech = (int(event.get("audio_start_ms") or 0), 0)
            self._partial = ""
        elif kind == "input_audio_buffer.speech_stopped":
            self._user_speaking = False
            self._speech = (self._speech[0], int(event.get("audio_end_ms") or 0))
            self._stopped_at = self.clock()
        elif kind == "conversation.item.input_audio_transcription.delta":
            self._partial += event.get("delta") or ""
            if self._turn:
                self.post({"type": "partial", "turn": self._turn, "text": self._partial})
        elif kind == "conversation.item.input_audio_transcription.completed":
            self._heard(str(event.get("transcript") or "").strip())
        elif kind == "conversation.item.input_audio_transcription.failed":
            if self._turn and not self._pending:
                start, end = self._speech
                self._post_heard(self._new_turn("", "Failed"), max(0, end - start))
        elif kind == "response.created":
            response_id = event["response"]["id"]
            self._active = response_id
            if self._requested:
                self._responses[response_id] = self._requested.popleft()
                self._request_ids.popleft()
        elif kind in ("response.audio.delta", "response.output_audio.delta"):
            self._audio_delta(event)
        elif kind == "response.done":
            response_id = (event.get("response") or {}).get("id", "")
            if response_id == self._active:
                self._active = ""
            what, turn = self._responses.pop(response_id, ("", None))
            self._done(what, turn)
        elif kind == "error":
            error = event.get("error") or {}
            self.post({"type": "error", "message": f"Voice Live: {error.get('message') or error}"})
            if self._request_ids and error.get("event_id") == self._request_ids[0]:  # our response was refused
                self._request_ids.popleft()
                self._done(*self._requested.popleft())

    def _done(self, what: str, turn: Turn | None) -> None:
        self._idle.set()
        if what:
            self.post({"type": "spoken", "kind": what})
        if what == "reply" and turn:
            self.on_turn(turn)

    def _audio_delta(self, event: dict[str, Any]) -> None:
        pcm = base64.b64decode(event.get("delta") or "")
        self.post(pcm)
        what, turn = self._responses.get(event.get("response_id", ""), ("", None))
        if not turn:
            return
        turn.agent_audio.extend(pcm)
        now = self.clock()
        if not turn.first_sound_ms and turn.stopped_at:
            turn.first_sound_ms = _ms(now - turn.stopped_at)
        if what == "reply" and not turn.answer_ms:
            turn.answer_ms = _ms(now - turn.stopped_at) if turn.stopped_at else 0
            turn.first_audio_ms = _ms(now - turn.reply_sent_at)

    async def _respond(self, event: dict[str, Any], kind: str, turn: Turn | None) -> None:
        await self._idle.wait()               # Voice Live runs one response at a time
        self._idle.clear()
        self._sent += 1
        event = event | {"event_id": f"{kind}-{self._sent}"}
        self._requested.append((kind, turn))
        self._request_ids.append(event["event_id"])
        await self.send(event)

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- the customer's turn ------------------------------------------------------------------------

    def _new_turn(self, heard: str, status: str) -> Turn:
        self._turns += 1
        start, end = self._speech
        return Turn(self._turns, self._stage, list(self.phrases), heard=heard, stt_status=status,
                    speech_ms=max(0, end - start), stopped_at=self._stopped_at,
                    customer_audio=bytes(self.audio[start * BYTES_PER_MS:end * BYTES_PER_MS]) if end else b"")

    def _heard(self, text: str) -> None:
        if not self._turn:
            return
        if says_something(text):
            start, end = self._speech
            if self._pending is None:
                self._pending, self._pending_start = self._new_turn(text, "Success"), start
            else:
                turn = self._pending
                turn.heard = f"{turn.heard} {text}"
                turn.speech_ms += max(0, end - start)
                turn.stopped_at = self._stopped_at
                if end:
                    turn.customer_audio = bytes(self.audio[self._pending_start * BYTES_PER_MS:end * BYTES_PER_MS])
        if self._pending:
            if self._dispatch:
                self._dispatch.cancel()
            wait_ms = self.settings.continue_ms if sounds_unfinished(self._pending.heard) else 0
            self._dispatch = asyncio.create_task(self._send_when_finished(wait_ms))

    async def _send_when_finished(self, wait_ms: int) -> None:
        await asyncio.sleep(wait_ms / 1000)
        if self._user_speaking or self._pending is None:
            return
        turn, self._pending, self._dispatch = self._pending, None, None
        self._post_heard(turn, turn.speech_ms)

    def _post_heard(self, turn: Turn, speech_ms: int) -> None:
        turn.sent = for_agent(turn.heard, turn.asked_stage) if turn.heard else ""
        now = self.clock()
        turn.end_of_speech_ms = _ms(now - turn.stopped_at) if turn.stopped_at else 0
        turn.reply_sent_at = now              # the page asks the agent now; the reply comes back as "speak"
        self.post({"type": "heard", "turn": self._turn, "status": turn.stt_status, "text": turn.heard,
                   "sent": turn.sent, "speech_ms": speech_ms, "quiet_mic": False})
        self._turn = 0                        # the page closes the turn when it gets "heard"
        if turn.stt_status == "Success":
            self._last = turn
