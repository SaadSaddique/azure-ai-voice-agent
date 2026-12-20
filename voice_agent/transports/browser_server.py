"""Voice Live for the web chat page (``ws://127.0.0.1:8770/voice``): the call button and the mic button.

The page keeps talking to the Menu Agent itself (``/chat``, same session, cards, forms and order panel); this
server only hears and speaks through Voice Live (``transports/browser.py``). The key stays here; the browser never
sees it.

Run next to the Menu Agent server, then open the chat page and press the call button:
    python -m voice_agent.transports.browser_server

Every call is saved under data/voice_runs/ (recordings, turns.jsonl, review.html), as the
terminal call is; the timings are printed per turn.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys

import uvicorn
from fastapi import FastAPI, WebSocket

from ..session.audio import RATE
from ..session.call import Turn
from ..session.config import (
    RUNS_DIR,
    ConfigError,
    describe,
    load_settings,
)
from ..session.connection import connect
from ..session.shared import RunRecorder, to_wav
from ..session.voice_call import show, summary
from .browser import APPROACH, WebBridge

PORT = 8770
app = FastAPI()
settings = None  # loaded in main


@app.websocket("/voice")
async def voice(ws: WebSocket) -> None:
    await ws.accept()
    outbox: asyncio.Queue = asyncio.Queue()  # one writer keeps audio and events in order
    turns: list[Turn] = []
    recorder: RunRecorder | None = None

    def on_turn(turn: Turn) -> None:
        nonlocal recorder
        if recorder is None:
            recorder = RunRecorder(bridge.session or "web-call", root=RUNS_DIR)
        if turn.customer_audio:
            recorder.save_audio(turn.turn, "customer", to_wav(turn.customer_audio, RATE))
        recorder.save_audio(turn.turn, "agent", to_wav(bytes(turn.agent_audio), RATE))
        recorder.log_turn(turn.record("web", settings.language))
        turns.append(turn)
        show(turn)

    async def writer() -> None:
        while True:
            item = await outbox.get()
            await (ws.send_bytes(item) if isinstance(item, bytes) else ws.send_json(item))

    sender = asyncio.create_task(writer())
    try:
        live = await connect(settings)
    except Exception as error:  # noqa: BLE001 - the reason goes to the page; the key never does
        await ws.send_json({"type": "error", "message": f"Voice Live connection failed: {type(error).__name__}"})
        sender.cancel()
        await ws.close()
        return
    bridge = WebBridge(settings, live, outbox.put_nowait, on_turn=on_turn)

    async def receiver() -> None:
        async for raw in live:
            await bridge.handle(json.loads(raw))

    listening = asyncio.create_task(receiver())
    try:
        await bridge.start()
        await asyncio.wait_for(bridge.ready.wait(), timeout=15)
        outbox.put_nowait(bridge.hello())
        print("\n☎  call started")
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                await bridge.page_audio(message["bytes"])
            elif message.get("text"):
                await bridge.page_event(json.loads(message["text"]))
    except Exception as error:  # noqa: BLE001
        print(f"voice connection ended: {type(error).__name__}: {error}")
    finally:
        listening.cancel()
        sender.cancel()
        await live.close()
        if recorder is not None:
            print(f"\nListen: {recorder.finish()}")
        summary(turns)


def main() -> int:
    global settings
    try:
        settings = dataclasses.replace(load_settings(), mode="relay")  # the page's agent is the brain
    except ConfigError as error:
        print(f"✗ {error}")
        return 1
    print(f"{APPROACH} for the chat page on ws://127.0.0.1:{PORT}/voice · " + " · ".join(describe(settings)))
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
