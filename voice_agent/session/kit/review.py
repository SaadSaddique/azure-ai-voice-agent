"""``review.html`` for a run: listen to both sides of every turn next to the text and the timings.

A plain local page (open the file in a browser). If ``evaluate.py`` has run, the page also shows
what each recognition setting heard for the customer's recording.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any

from .recorder import AUDIO

STYLE = """
body{font:14px/1.5 system-ui,sans-serif;margin:24px;color:#19263a;background:#f5f8fc}
h1{font-size:20px;margin:0 0 4px}.meta{color:#6d7b91;margin-bottom:16px}
.turn{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px 16px;margin:12px 0}
.row{display:grid;grid-template-columns:110px 1fr;gap:6px 12px;align-items:center}
.who{font-weight:700;color:#102d52}.muted{color:#6d7b91;font-size:12px}audio{width:100%;max-width:420px}
.times span{display:inline-block;margin-right:12px}.bad{color:#b42318}.alt{font-size:12px;border-collapse:collapse;margin-top:8px}
.alt td,.alt th{border:1px solid #e2e8f0;padding:3px 8px;text-align:left}.best{background:#e9f8f0}
"""


def _audio(folder: Path, turn: int, role: str) -> str:
    for path in (folder / AUDIO / f"turn-{turn:02d}-{role}.wav", folder / f"turn-{turn:02d}-{role}.wav"):
        if path.exists():
            return f'<audio controls preload="none" src="{escape(str(path.relative_to(folder)))}"></audio>'
    return '<span class="muted">(no recording)</span>'


def _times(record: dict[str, Any]) -> str:
    keys = [("end_of_speech_ms", "you stopped → text"), ("agent_ms", "agent"), ("first_audio_ms", "first audio"),
            ("first_sound_ms", "first sound"), ("answer_ms", "answer"), ("stt_ms", "speech→text"),
            ("tts_ms", "text→speech"), ("total_ms", "total")]
    parts = [f"<span>{label}: <b>{record[key]} ms</b></span>" for key, label in keys if record.get(key) is not None]
    if record.get("filler"):
        parts.append(f"<span>filler: “{escape(record['filler'])}”</span>")
    return "".join(parts)


def _alternatives(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    best = min((r.get("wer") for r in rows if r.get("wer") is not None), default=None)
    body = "".join(
        f"<tr class='{'best' if best is not None and r.get('wer') == best else ''}'><td>{escape(r['variant'])}</td>"
        f"<td>{escape(r['text'])}</td><td>{'' if r.get('confidence') is None else f'{r['confidence']:.2f}'}</td>"
        f"<td>{'' if r.get('wer') is None else f'{r['wer']:.0%}'}</td></tr>"
        for r in rows)
    return ("<table class='alt'><tr><th>setting</th><th>heard</th><th>confidence</th><th>error</th></tr>"
            f"{body}</table>")


def render(folder: Path) -> Path:
    log = folder / "turns.jsonl"
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    results = folder / "eval" / "results.json"
    alternatives: dict[int, list[dict[str, Any]]] = {}
    truth: dict[int, str] = {}
    if results.exists():
        data = json.loads(results.read_text(encoding="utf-8"))
        for row in data.get("rows", []):
            alternatives.setdefault(row["turn"], []).append(row)
        truth = {int(k): v for k, v in data.get("truth", {}).items()}
    turns = []
    for record in records:
        number = record["turn"]
        heard = record.get("heard") or f"(not understood: {record.get('stt_status')})"
        confidence = record.get("confidence")
        asked = record.get("asked_stage")
        said = f"<div class='muted'>you said: {escape(truth[number])}</div>" if number in truth else ""
        turns.append(
            f"<div class='turn'><div class='muted'>turn {number}" + (f" · answering: {escape(asked)}" if asked else "")
            + "</div><div class='row'>"
            f"<div class='who'>Customer</div><div>{_audio(folder, number, 'customer')}<div>{escape(heard)}"
            + (f" <span class='muted'>(confidence {confidence:.2f})</span>" if confidence is not None else "")
            + f"</div>{said}{_alternatives(alternatives.get(number, []))}</div>"
            f"<div class='who'>Agent</div><div>{_audio(folder, number, 'agent')}"
            f"<div>{escape(record.get('spoken') or record.get('reply') or '')}</div></div>"
            f"<div class='who'>Timing</div><div class='times muted'>{_times(record)}</div></div></div>")
    page = (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Voice run {escape(folder.name)}</title>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'><style>{STYLE}</style></head><body>"
            f"<h1>Voice run {escape(folder.name)}</h1><div class='meta'>{len(records)} turns</div>{''.join(turns)}"
            "</body></html>")
    path = folder / "review.html"
    path.write_text(page, encoding="utf-8")
    return path
