"""Opens the Voice Live WebSocket. The key goes in the ``api-key`` header, never in the URL or a log."""

from __future__ import annotations

import ssl
from typing import Any

from .config import Settings
from .protocol import websocket_url


def tls_context() -> ssl.SSLContext:
    """The certifi CA bundle (python.org Python on macOS has no system roots; see voice_gpt)."""
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


async def connect(settings: Settings) -> Any:
    from websockets.asyncio.client import connect as ws_connect

    return await ws_connect(websocket_url(settings), additional_headers={"api-key": settings.api_key},
                            ssl=tls_context(), max_size=None, open_timeout=15, ping_interval=20)
