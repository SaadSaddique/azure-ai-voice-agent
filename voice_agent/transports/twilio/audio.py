"""Phone audio ↔ Voice Live audio (pure functions, numpy).

Twilio Media Streams: 8 kHz G.711 μ-law mono. Voice Live (our session): PCM16 24 kHz mono. ``audioop`` is gone
in Python 3.14, so the μ-law codec is written out here (ITU-T G.711, the standard bias-and-segment method).
"""

from __future__ import annotations

import numpy as np

PHONE_RATE = 8_000
FACTOR = 3                      # 24 kHz / 8 kHz
_BIAS, _CLIP = 0x84, 32_635


def _decode_table() -> np.ndarray:
    codes = ~np.arange(256, dtype=np.int32) & 0xFF
    exponent, mantissa = (codes >> 4) & 0x07, codes & 0x0F
    magnitude = (((mantissa << 3) + _BIAS) << exponent) - _BIAS
    return np.where(codes & 0x80, -magnitude, magnitude).astype(np.int16)


_DECODE = _decode_table()


def ulaw_to_pcm16(data: bytes) -> np.ndarray:
    return _DECODE[np.frombuffer(data, dtype=np.uint8)]


def pcm16_to_ulaw(samples: np.ndarray) -> bytes:
    pcm = samples.astype(np.int32)
    sign = np.where(pcm < 0, 0x80, 0)
    magnitude = np.minimum(np.abs(pcm), _CLIP) + _BIAS
    exponent = np.clip(np.floor(np.log2(magnitude)).astype(np.int32) - 7, 0, 7)
    mantissa = (magnitude >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa) & 0xFF).astype(np.uint8).tobytes()


def phone_to_live(data: bytes) -> bytes:
    """μ-law 8 kHz → PCM16 24 kHz (linear interpolation)."""
    samples = ulaw_to_pcm16(data).astype(np.float32)
    if not samples.size:
        return b""
    positions = np.arange(samples.size * FACTOR, dtype=np.float32) / FACTOR
    return np.interp(positions, np.arange(samples.size), samples).astype(np.int16).tobytes()


def live_to_phone(pcm: bytes) -> bytes:
    """PCM16 24 kHz → μ-law 8 kHz (mean of each 3 samples: a simple low-pass before keeping every third).

    ``pcm`` must hold a whole number of 3-sample groups (6 bytes); the phone speaker keeps the rest for the next
    chunk.
    """
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.int32)
    if not samples.size:
        return b""
    return pcm16_to_ulaw(samples.reshape(-1, FACTOR).mean(axis=1).round().astype(np.int16))
