"""Hands-free voice conversation with the Menu Agent through the Voice Live API.

Voice Live hears and speaks; the Menu Agent (LangGraph, unchanged, via /chat) decides every answer.
All settings: README.md (VOICE_LIVE_* in .env).

Run while the Menu Agent server is running:

    python -m voice_agent.session.voice_call                # relay (default)
    python -m voice_agent.session.voice_call --mode tool    # the realtime model calls the agent
    python -m voice_agent.session.voice_call --typed        # type, hear the voice

Laptop speakers are fine: the mic is closed while the agent speaks (VOICE_LIVE_BARGE_IN=true with headphones
to talk over the agent). Runs are saved under data/voice_runs/.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import statistics
import sys

from .audio import RATE, Microphone, Speaker
from .call import Turn, VoiceLiveCall
from .config import RUNS_DIR, ConfigError, describe, load_settings
from .connection import connect
from .shared import AgentError, MenuAgentClient, RunRecorder, to_wav

QUIT = {"q", "quit", "exit"}


def show(turn: Turn) -> None:
    print(f"\r  You:   {turn.heard or f'(not understood: {turn.stt_status})':<100}")
    if turn.filler:
        print(f"  Agent: ({turn.filler})")
    print(f"  Agent: {turn.said_by_model or turn.spoken}")
    print(f"  ⏱  you stopped → text {turn.end_of_speech_ms} ms · agent {turn.agent_ms} ms · first sound "
          f"{turn.first_sound_ms} ms · answer {turn.answer_ms} ms (first audio {turn.first_audio_ms} ms)"
          + (" · interrupted" if turn.interrupted else ""))


def summary(turns: list[Turn]) -> None:
    timed = [t for t in turns if t.answer_ms]
    if not timed:
        return
    def median(name: str) -> int:
        return round(statistics.median(getattr(t, name) for t in timed))
    print(f"\n{len(turns)} turns · median: you stopped → text {median('end_of_speech_ms')} ms · agent "
          f"{median('agent_ms')} ms · first sound {median('first_sound_ms')} ms · answer {median('answer_ms')} ms"
          f" · first audio {median('first_audio_ms')} ms")


async def run(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
        if args.mode:
            settings = dataclasses.replace(settings, mode=args.mode)
        agent = MenuAgentClient(settings.agent_url)
        agent.health()
    except (ConfigError, AgentError) as error:
        print(f"✗ {error}")
        return 1
    recorder = RunRecorder(agent.session_id, root=RUNS_DIR)
    turns: list[Turn] = []

    def on_turn(turn: Turn) -> None:
        if turn.customer_audio:
            recorder.save_audio(turn.turn, "customer", to_wav(turn.customer_audio, RATE))
        recorder.save_audio(turn.turn, "agent", to_wav(bytes(turn.agent_audio), RATE))
        recorder.log_turn(turn.record(settings.mode, settings.language))
        turns.append(turn)
        show(turn)
        print("\n  🎙  listening…" if not args.typed else "")

    try:
        ws = await connect(settings)
    except Exception as error:  # noqa: BLE001 - the reason is printed; the key never is
        print(f"✗ Voice Live connection failed: {type(error).__name__}: {error}")
        return 1
    speaker = Speaker()
    call = VoiceLiveCall(settings, agent, ws, speaker, filler_after_ms=None if args.no_filler else settings.filler_after_ms,
                         on_turn=on_turn, on_partial=lambda text: print(f"\r  … {text[-100:]:<100}", end="", flush=True),
                         on_note=lambda text: print(f"\n  {text}"))
    loop = asyncio.get_running_loop()
    blocks: asyncio.Queue[bytes] = asyncio.Queue()
    microphone = Microphone(lambda block: loop.call_soon_threadsafe(blocks.put_nowait, block))
    receiver = asyncio.create_task(call.receive())
    try:
        await call.start()
        await asyncio.wait_for(call.ready.wait(), timeout=15)
        speaker.start()
        print("Voice Live chat · " + " · ".join(describe(settings)))
        if args.typed:
            await typed_turns(call)
        else:
            microphone.start()
            print("Ctrl+C to stop. Start talking whenever you like.\n\n  🎙  listening…")
            while not receiver.done():
                await call.send_mic(await blocks.get())
            if receiver.exception():
                print(f"\n✗ Voice Live connection ended: {receiver.exception()}")
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except TimeoutError:
        print("✗ Voice Live did not confirm the session (see the error above).")
    finally:
        microphone.close()
        receiver.cancel()
        await ws.close()
        speaker.close()
    print(f"\nListen: {recorder.finish()}")
    summary(turns)
    return 0


async def typed_turns(call: VoiceLiveCall) -> None:
    """Type the customer turns; the reply is spoken by Voice Live (checks the voice without a microphone)."""
    while True:
        text = (await asyncio.to_thread(input, "\nYou (typed, q to quit): ")).strip()
        if text.lower() in QUIT:
            return
        if text:
            await call.typed(text)


def main() -> int:
    parser = argparse.ArgumentParser(description="Voice conversation with the Menu Agent through Voice Live.")
    parser.add_argument("--mode", choices=("relay", "tool"), help="default: VOICE_LIVE_MODE or relay")
    parser.add_argument("--typed", action="store_true", help="type the customer turns instead of speaking")
    parser.add_argument("--no-filler", action="store_true",
                        help="never play a filler while the agent works (else VOICE_LIVE_FILLER_AFTER_MS)")
    args = parser.parse_args()
    if args.typed and args.mode == "tool":
        parser.error("--typed works in relay mode only")
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
