"""One Voice Live call: the event loop between the microphone, Voice Live, the Menu Agent and the speaker.

Turn (relay mode):
    speech_started → speech_stopped → transcription.completed → (more speech joins the same turn) → normalizer
    → Menu Agent /chat → (filler if the agent is slow) → spoken text → response.create (pre-generated) → audio

One customer turn is everything said until the customer stops: an utterance that sounds unfinished (no . ? !)
waits ``continue_ms`` for the rest, and any new speech before the turn goes to the agent joins it. Barge-in off
(the default, for laptop speakers): the microphone sends silence while the agent's voice plays, so the agent
never hears itself.

Turn (tool mode): the realtime model calls ``menu_agent``; the tool result is the same agent reply, which the
model is then asked to read aloud.

Timings use the same names as the earlier voice prototypes (``turns.jsonl``, review page), measured from the moment
Voice Live reports the end of speech.
"""

from __future__ import annotations

import asyncio
import base64
import itertools
import json
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import prompts, protocol
from .audio import BYTES_PER_MS
from .config import Settings
from .shared import (
    FILLERS,
    AgentError,
    AgentReply,
    MenuAgentClient,
    for_agent,
    phrases_for,
    to_spoken,
)

AGENT_FAILED = "Sorry, something went wrong on my side. Could you say that again?"
ORDER_SAVED = "saved"  # the /chat result's ``order_persistence`` on the one turn that confirmed and saved the order
HESITATIONS = frozenset({"um", "umm", "uh", "uhm", "hmm", "hm", "mm", "mhm", "er", "erm", "ah"})
_WORD = re.compile(r"[\w']+")


def sounds_unfinished(text: str) -> bool:
    """The transcription model ends a finished sentence with . ? or ! (same rule as voice_gpt)."""
    return bool(text) and text.rstrip()[-1] not in ".?!"


def says_something(text: str) -> bool:
    """False for a hesitation alone ("Um,"): nothing to send to the agent."""
    return any(word not in HESITATIONS for word in _WORD.findall(text.lower()))


@dataclass
class Turn:
    turn: int
    asked_stage: str | None
    phrase_list: list[str]
    heard: str = ""
    sent: str = ""
    stt_status: str = "Success"
    reply: str = ""
    spoken: str = ""
    said_by_model: str = ""      # tool mode: what the realtime model actually said
    stage: str | None = None
    speech_ms: int = 0
    end_of_speech_ms: int = 0
    agent_ms: int = 0
    filler: str = ""
    first_sound_ms: int = 0
    answer_ms: int = 0
    first_audio_ms: int = 0
    interrupted: bool = False
    stopped_at: float = field(default=0.0, repr=False)
    reply_sent_at: float = field(default=0.0, repr=False)
    customer_audio: bytes = field(default=b"", repr=False)
    agent_audio: bytearray = field(default_factory=bytearray, repr=False)

    def record(self, mode: str, language: str) -> dict[str, Any]:
        keys = ("turn", "asked_stage", "heard", "sent", "stt_status", "reply", "spoken", "said_by_model", "stage",
                "speech_ms", "end_of_speech_ms", "agent_ms", "filler", "first_sound_ms", "answer_ms",
                "first_audio_ms", "interrupted")
        data = {key: getattr(self, key) for key in keys}
        # the voice prompt that spoke in tool mode (relay mode sends none),
        prompt = prompts.TOOL_SESSION.id if mode == "tool" else None
        return data | {"mode": mode, "language": language, "phrases": len(self.phrase_list),
                       "phrase_list": self.phrase_list, "confidence": None, "cached": False, "voice_prompt": prompt}


class VoiceLiveCall:
    def __init__(self, settings: Settings, agent: MenuAgentClient, ws: Any, speaker: Any, *,
                 filler_after_ms: int | None = 1500, on_turn: Callable[[Turn], None] = lambda _turn: None,
                 on_partial: Callable[[str], None] = lambda _text: None,
                 on_note: Callable[[str], None] = lambda _text: None, clock: Callable[[], float] = time.monotonic):
        self.settings, self.agent, self.ws, self.speaker = settings, agent, ws, speaker
        self.filler_after_ms = filler_after_ms
        self.on_turn, self.on_partial, self.on_note, self.clock = on_turn, on_partial, on_note, clock
        self.ready = asyncio.Event()
        self.stage: str | None = None
        self.phrases = call_phrases()
        self.audio = bytearray()                 # everything sent to Voice Live (customer recordings are cut from it)
        self._turns = 0
        self._speech: tuple[int, int] = (0, 0)   # audio_start_ms, audio_end_ms of the last utterance
        self._stopped_at = 0.0
        self._partial = ""
        self._user_speaking = False
        self._pending: Turn | None = None        # the customer turn being collected (relay)
        self._pending_start = 0                  # its audio_start_ms
        self._dispatch: asyncio.Task | None = None  # sends the pending turn once the customer has finished
        self._audible_until = 0.0                # barge-in off: the mic is closed until then
        self._last_turn: Turn | None = None
        self._idle = asyncio.Event()             # no response is being generated
        self._idle.set()
        self._requested: deque[tuple[str, Turn | None]] = deque()  # response.create sent, response.created not yet
        self._request_ids: deque[str] = deque()  # their event ids, to match a refusal (error.event_id)
        self._sent = 0
        self._responses: dict[str, tuple[str, Turn | None]] = {}
        self._dropped: set[str] = set()          # interrupted responses: late audio is not played
        self._active: str | None = None
        self._agent_lock = asyncio.Lock()
        self._fillers = itertools.cycle(FILLERS)
        self._tasks: set[asyncio.Task] = set()
        self.ending = False                      # the order is confirmed; the call ends after the goodbye

    # --- sending ------------------------------------------------------------------------------------

    async def send(self, event: dict[str, Any]) -> None:
        await self.ws.send(json.dumps(event))

    async def start(self) -> None:
        await self.send(protocol.session_update(self.settings, self.phrases))

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.extend(pcm)
        await self.send(protocol.append_audio(pcm))

    async def send_mic(self, pcm: bytes) -> None:
        """A microphone block; silence instead while the agent can be heard (barge-in off)."""
        if not self.settings.barge_in and self.agent_audible():
            pcm = bytes(len(pcm))
        await self.send_audio(pcm)

    def goodbye_heard(self) -> bool:
        """the order was confirmed on this call and everything said since (the
        confirmation and its goodbye) has been played to the caller: the call can be hung up."""
        return (self.ending and self._idle.is_set() and not self._requested and not self._agent_lock.locked()
                and self.speaker.pending_ms() == 0)

    def agent_audible(self) -> bool:
        left = self.speaker.pending_ms()
        now = self.clock()
        if left:
            self._audible_until = now + (left + self.settings.echo_tail_ms) / 1000
        return now < self._audible_until

    async def _respond(self, event: dict[str, Any], kind: str, turn: Turn | None) -> None:
        """Send one response.create when no other response is running (Voice Live allows one at a time)."""
        await self._idle.wait()
        self._idle.clear()
        self._sent += 1
        event = event | {"event_id": f"{kind}-{self._sent}"}
        self._requested.append((kind, turn))
        self._request_ids.append(event["event_id"])
        if kind == "reply" and turn:
            turn.reply_sent_at = self.clock()
        await self.send(event)

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- receiving ----------------------------------------------------------------------------------

    async def receive(self) -> None:
        async for raw in self.ws:
            await self.handle(json.loads(raw))

    async def handle(self, event: dict[str, Any]) -> None:
        kind = event.get("type", "")
        if kind == "session.updated":
            self.ready.set()
        elif kind == "input_audio_buffer.speech_started":
            self._user_speaking = True
            if self._dispatch:                   # the customer goes on: the turn is not finished yet
                self._dispatch.cancel()
                self._dispatch = None
            if self.settings.barge_in:           # the customer talks over the agent
                self._interrupt()
            self._speech = (int(event.get("audio_start_ms") or 0), 0)
            self._partial = ""
        elif kind == "input_audio_buffer.speech_stopped":
            self._user_speaking = False
            self._speech = (self._speech[0], int(event.get("audio_end_ms") or 0))
            self._stopped_at = self.clock()
        elif kind == "conversation.item.input_audio_transcription.delta":
            self._partial += event.get("delta") or ""
            self.on_partial(self._partial)
        elif kind == "conversation.item.input_audio_transcription.completed":
            self._heard(str(event.get("transcript") or "").strip(), "Success")
        elif kind == "conversation.item.input_audio_transcription.failed":
            self.on_note(f"transcription failed: {(event.get('error') or {}).get('message', '')}")
            self._heard("", "Failed")
        elif kind == "response.created":
            response_id = event["response"]["id"]
            if self._requested:
                self._responses[response_id] = self._requested.popleft()
                self._request_ids.popleft()
            else:  # tool mode: a response the model started itself
                self._responses[response_id] = ("model", self._last_turn)
            self._active = response_id
            self._idle.clear()
        elif kind in ("response.audio.delta", "response.output_audio.delta"):
            self._audio_delta(event)
        elif kind in ("response.audio_transcript.delta", "response.output_audio_transcript.delta"):
            what, turn = self._responses.get(event.get("response_id", ""), ("", None))
            if turn and what in ("model", "reply") and self.settings.mode == "tool":
                turn.said_by_model += event.get("delta") or ""
        elif kind == "response.function_call_arguments.done":
            self._spawn(self._tool_call(event))
        elif kind == "response.done":
            response_id = (event.get("response") or {}).get("id", "")
            what, turn = self._responses.get(response_id, ("", None))
            if response_id == self._active:
                self._active = None
            self._idle.set()
            if what == "reply" and turn:
                self.on_turn(turn)
        elif kind == "error":
            error = event.get("error") or {}
            self.on_note(f"✗ Voice Live: {error.get('message') or error}")
            if self._request_ids and error.get("event_id") == self._request_ids[0]:  # our response.create was refused
                self._request_ids.popleft()
                _, turn = self._requested.popleft()
                self._idle.set()
                if turn:
                    self.on_turn(turn)  # recorded without audio

    def _interrupt(self) -> None:
        self.speaker.clear()
        if self._active:
            self._dropped.add(self._active)
            _, turn = self._responses.get(self._active, ("", None))
            if turn:
                turn.interrupted = True

    def _audio_delta(self, event: dict[str, Any]) -> None:
        response_id = event.get("response_id", "")
        if response_id in self._dropped:
            return
        pcm = base64.b64decode(event.get("delta") or "")
        self.speaker.feed(pcm)
        what, turn = self._responses.get(response_id, ("", None))
        if not turn:
            return
        turn.agent_audio.extend(pcm)
        now = self.clock()
        if not turn.first_sound_ms and turn.stopped_at:
            turn.first_sound_ms = _ms(now - turn.stopped_at)
        if what == "reply" and not turn.answer_ms:
            turn.answer_ms = _ms(now - turn.stopped_at) if turn.stopped_at else 0
            turn.first_audio_ms = _ms(now - turn.reply_sent_at)

    def _new_turn(self, heard: str, status: str) -> Turn:
        self._turns += 1
        start, end = self._speech
        turn = Turn(self._turns, self.stage, list(self.phrases), heard=heard, stt_status=status,
                    speech_ms=max(0, end - start), stopped_at=self._stopped_at,
                    end_of_speech_ms=_ms(self.clock() - self._stopped_at) if self._stopped_at else 0,
                    customer_audio=bytes(self.audio[start * BYTES_PER_MS:end * BYTES_PER_MS]) if end else b"")
        self._last_turn = turn
        return turn

    def _heard(self, text: str, status: str) -> None:
        if self.settings.mode == "tool":   # the model calls the agent; keep the transcript for the record
            if self._last_turn and not self._last_turn.heard and self._last_turn.stt_status == "Pending":
                self._last_turn.heard, self._last_turn.stt_status = text, status  # the tool call came first
            else:
                self._new_turn(text, status)
            return
        if says_something(text):
            self._collect(text, status)
        elif self._pending:      # only a hesitation: the turn collected so far still has to go
            self._schedule()

    def _collect(self, text: str, status: str) -> None:
        """Add an utterance to the customer turn, then send the turn once the customer has finished."""
        start, end = self._speech
        turn = self._pending
        if turn is None:
            turn = self._pending = self._new_turn(text, status)
            self._pending_start = start
        else:
            turn.heard = f"{turn.heard} {text}"
            turn.speech_ms += max(0, end - start)
            turn.stopped_at = self._stopped_at
            if end:
                turn.customer_audio = bytes(self.audio[self._pending_start * BYTES_PER_MS:end * BYTES_PER_MS])
        self._schedule()

    def _schedule(self) -> None:
        if self._dispatch:
            self._dispatch.cancel()
        wait_ms = self.settings.continue_ms if self._pending and sounds_unfinished(self._pending.heard) else 0
        self._dispatch = asyncio.create_task(self._send_when_finished(wait_ms))

    async def _send_when_finished(self, wait_ms: int) -> None:
        await asyncio.sleep(wait_ms / 1000)
        if self._user_speaking or self._pending is None:
            return
        turn, self._pending, self._dispatch = self._pending, None, None
        if turn.stopped_at:
            turn.end_of_speech_ms = _ms(self.clock() - turn.stopped_at)
        self._spawn(self._relay(turn))

    # --- the agent ----------------------------------------------------------------------------------

    async def _ask_agent(self, turn: Turn, said: str) -> None:
        """The agent's reply for this turn, with a filler when it is slow."""
        turn.sent = for_agent(said, turn.asked_stage)
        started = self.clock()
        task = asyncio.create_task(asyncio.to_thread(self.agent.send, turn.sent))
        if self.filler_after_ms is not None:
            done, _ = await asyncio.wait({task}, timeout=self.filler_after_ms / 1000)
            if not done:
                turn.filler = next(self._fillers)
                await self._respond(protocol.say(turn.filler), "filler", turn)
        try:
            reply: AgentReply | None = await task
        except AgentError as error:
            self.on_note(f"✗ {error}")
            reply = None
        turn.agent_ms = _ms(self.clock() - started)
        turn.reply = reply.text if reply else AGENT_FAILED
        turn.spoken = to_spoken(turn.reply) or turn.reply
        if reply:
            turn.stage = self.stage = reply.stage
            if (reply.raw or {}).get("order_persistence") == ORDER_SAVED:
                self.ending = True  # this reply confirmed the order

    async def _relay(self, turn: Turn) -> None:
        async with self._agent_lock:     # one agent turn at a time, in the order spoken
            turn.asked_stage = self.stage  # the question this answer goes to: the one asked last, not at hearing
            await self._ask_agent(turn, turn.heard)
            await self._respond(protocol.say(turn.spoken), "reply", turn)

    async def greet(self, text: str) -> None:
        """Say the opening line when the call connects (on a phone the agent speaks first)."""
        await self._respond(protocol.say(to_spoken(text) or text), "greeting", None)

    async def say(self, text: str, stage: str | None = None, ending: bool = False) -> None:
        """Speak a line the caller didn't ask for on the call (what a tap in their WhatsApp chat did), after
        any answer being worked on; ``stage`` is where that left the order. ``ending``: the tap confirmed the
        order, so the call ends once this has been said."""
        async with self._agent_lock:
            if stage:
                self.stage = stage
            if ending:
                self.ending = True
            await self._respond(protocol.say(to_spoken(text) or text), "announce", None)

    async def typed(self, text: str) -> None:
        """A typed customer turn (relay): the reply is spoken by Voice Live; returns when it has been said."""
        self._stopped_at = self.clock()
        await self._relay(self._new_turn(text, "Success"))
        await self._idle.wait()

    async def _tool_call(self, event: dict[str, Any]) -> None:
        if event.get("name") != protocol.TOOL_NAME:
            return
        try:
            said = str(json.loads(event.get("arguments") or "{}").get("customer_said") or "")
        except json.JSONDecodeError:
            said = ""
        async with self._agent_lock:
            fresh = self._last_turn and not self._last_turn.reply
            turn = self._last_turn if fresh else self._new_turn("", "Pending")
            await self._ask_agent(turn, said or turn.heard)
            await self.send(protocol.tool_output(event["call_id"], turn.spoken))
            await self._respond(protocol.speak_tool_result(), "reply", turn)


def call_phrases() -> list[str]:
    """Context words for the whole call (Voice Live takes them once): the base words plus dates, times, numbers
    and email words of the questions the agent asks."""
    words: list[str] = []
    for stage in (None, "event_date", "eating_time", "customer_email", "guest_count"):
        words += [word for word in phrases_for(stage) if word not in words]
    return words


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))
