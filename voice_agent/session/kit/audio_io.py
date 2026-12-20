"""Microphone and speaker on this machine (16 kHz, 16-bit, mono WAV everywhere).

``sounddevice`` is imported only when the microphone or speaker is used, so the rest of the
package (and its tests) work without audio hardware.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import wave

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH = 2  # bytes (16-bit)


def to_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(CHANNELS)
        out.setsampwidth(SAMPLE_WIDTH)
        out.setframerate(rate)
        out.writeframes(pcm)
    return buffer.getvalue()


def duration_ms(wav: bytes) -> int:
    with wave.open(io.BytesIO(wav), "rb") as audio:
        return round(audio.getnframes() * 1000 / audio.getframerate())


def record_until_enter() -> bytes:
    """Record from the default microphone until the user presses Enter (push-to-talk)."""
    import sounddevice as sd

    chunks: list[bytes] = []

    def collect(data, _frames, _time, status) -> None:  # called on the audio thread
        if status:
            print(f"(audio: {status})")
        chunks.append(bytes(data))

    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16", callback=collect):
        input("  🎙  Recording… press Enter to stop.")
    return to_wav(b"".join(chunks))


def play(wav: bytes) -> None:
    """Play a WAV and wait until it ends (sounddevice; macOS ``afplay`` as a fallback)."""
    try:
        import numpy as np
        import sounddevice as sd
    except ImportError:
        _play_with_afplay(wav)
        return
    with wave.open(io.BytesIO(wav), "rb") as audio:
        frames = np.frombuffer(audio.readframes(audio.getnframes()), dtype=np.int16)
        sd.play(frames, samplerate=audio.getframerate())
        sd.wait()


def _play_with_afplay(wav: bytes) -> None:
    player = shutil.which("afplay")
    if not player:
        raise RuntimeError("No audio output: install sounddevice (see requirements.txt).")
    with tempfile.NamedTemporaryFile(suffix=".wav") as file:
        file.write(wav)
        file.flush()
        subprocess.run([player, file.name], check=True)
