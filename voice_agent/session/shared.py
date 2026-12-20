"""The parts reused from the earlier voice prototypes (copied into ``kit/``; the prototypes are archived).

Agent client, spoken text, normalizer, context words per question, recordings and review page: the same
code as the prototypes used, so the runs can be compared turn by turn.
"""

from __future__ import annotations

from .kit.agent_client import AgentError, AgentReply, MenuAgentClient
from .kit.audio_io import to_wav
from .kit.normalize import for_agent
from .kit.phrases import phrases_for
from .kit.recorder import RunRecorder
from .kit.spoken import to_spoken

FILLERS = ("One moment.", "Okay, one moment.", "Alright, let me check.")

__all__ = ["FILLERS", "AgentError", "AgentReply", "MenuAgentClient", "RunRecorder", "for_agent",
           "phrases_for", "to_spoken", "to_wav"]
