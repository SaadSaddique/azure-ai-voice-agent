"""Keeps every turn of a run so it can be listened to and evaluated afterwards.

    runs/<time>-<session>/
        audio/turn-01-customer.wav   what the customer said
        audio/turn-01-agent.wav      what the agent answered
        turns.jsonl                  one JSON line per turn: text, confidence, stage, timings
        conversation.md              the conversation as text
        review.html                  open in a browser: both recordings per turn with text and timings
        eval/                        written by evaluate.py

The folder holds personal data (voices, names, addresses): it stays local and is git-ignored.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import RUNS_DIR

AUDIO = "audio"


class RunRecorder:
    def __init__(self, session_id: str, root: Path = RUNS_DIR) -> None:
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        self.folder = root / f"{stamp}-{session_id[-8:]}"
        (self.folder / AUDIO).mkdir(parents=True, exist_ok=True)
        self._log = self.folder / "turns.jsonl"
        self._conversation = self.folder / "conversation.md"
        self._conversation.write_text(f"# Voice run {self.folder.name}\n\nSession `{session_id}`\n\n",
                                      encoding="utf-8")

    def save_audio(self, turn: int, role: str, wav: bytes) -> Path:
        path = self.folder / AUDIO / f"turn-{turn:02d}-{role}.wav"
        path.write_bytes(wav)
        return path

    def log_turn(self, record: dict[str, Any]) -> None:
        with self._log.open("a", encoding="utf-8") as out:
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
        heard = record.get("heard") or f"(not understood: {record.get('stt_status')})"
        with self._conversation.open("a", encoding="utf-8") as out:
            out.write(f"**{record['turn']}. Customer:** {heard}\n\n**Agent:** {record.get('spoken', '')}\n\n")

    def finish(self) -> Path:
        """Write the listening page for this run; returns its path."""
        from .review import render

        return render(self.folder)
