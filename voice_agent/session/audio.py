"""Microphone and speaker at 24 kHz mono PCM16 (the Voice Live format).

The speaker can be cleared at once when the customer starts talking over the agent (barge-in).
``sounddevice`` is imported only when used, so tests run without audio hardware.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

RATE = 24_000
BYTES_PER_MS = RATE * 2 // 1000
BLOCK = 960  # 40 ms


class Speaker:
    def __init__(self) -> None:
        self._buffer = bytearray()
        self._lock = threading.Lock()
        self._stream = None

    def start(self) -> None:
        import sounddevice as sd

        def fill(out, frames, _time, _status) -> None:  # audio thread
            need = frames * 2
            with self._lock:
                chunk = bytes(self._buffer[:need])
                del self._buffer[:need]
            out[:len(chunk)] = chunk
            out[len(chunk):] = b"\x00" * (need - len(chunk))

        self._stream = sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=fill)
        self._stream.start()

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            self._buffer.extend(pcm)

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()

    def pending_ms(self) -> int:
        with self._lock:
            return len(self._buffer) // BYTES_PER_MS

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()


class Microphone:
    """Calls ``on_block`` with 40 ms PCM16 blocks from the default input device."""

    def __init__(self, on_block: Callable[[bytes], None]) -> None:
        self._on_block = on_block
        self._stream = None

    def start(self) -> None:
        import sounddevice as sd

        self._stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK,
                                         callback=lambda data, _frames, _time, _status: self._on_block(bytes(data)))
        self._stream.start()

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
