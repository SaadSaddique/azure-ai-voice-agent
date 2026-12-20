"""Talks to the running Menu Agent over its ``/chat`` API, exactly like the web chat does.

The agent keeps the conversation state; this client only keeps the session id and the session
capability cookie the server issues. The cookie is sent back by hand because the server marks it
``Secure`` and the local server runs on plain http.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

CAPABILITY_COOKIE = "menu_agent_session_capabilities"


class AgentError(RuntimeError):
    """The Menu Agent could not be reached or refused the turn."""


@dataclass(frozen=True)
class AgentReply:
    text: str
    stage: str | None
    status: str | None
    raw: dict[str, Any] = field(repr=False)


class MenuAgentClient:
    def __init__(self, base_url: str, session_id: str | None = None, client: httpx.Client | None = None,
                 timeout: float = 45.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.session_id = session_id or f"voice-{uuid.uuid4()}"
        self._client = client or httpx.Client(timeout=timeout)
        self._capability: str | None = None

    def health(self) -> dict[str, Any]:
        try:
            response = self._client.get(f"{self.base_url}/health")
        except httpx.HTTPError as error:
            raise AgentError(f"Menu Agent is not reachable at {self.base_url} ({type(error).__name__}). "
                             "Start it first (see README).") from error
        if response.status_code != 200:
            raise AgentError(f"Menu Agent health check failed: HTTP {response.status_code}")
        return response.json()

    def send(self, message: str) -> AgentReply:
        headers = {"Cookie": f"{CAPABILITY_COOKIE}={self._capability}"} if self._capability else {}
        try:
            response = self._client.post(f"{self.base_url}/chat", headers=headers,
                                         json={"session_id": self.session_id, "message": message})
        except httpx.HTTPError as error:
            raise AgentError(f"Menu Agent request failed ({type(error).__name__})") from error
        if response.status_code != 200:
            detail = response.json().get("detail") if "json" in response.headers.get("content-type", "") else ""
            raise AgentError(f"Menu Agent returned HTTP {response.status_code}: {detail or response.text[:200]}")
        issued = response.cookies.get(CAPABILITY_COOKIE)
        if issued:
            self._capability = issued
        body = response.json()
        state = body.get("order_state") or {}
        return AgentReply(text=str(body.get("reply") or ""), stage=state.get("stage"), status=body.get("status"),
                          raw=body)
