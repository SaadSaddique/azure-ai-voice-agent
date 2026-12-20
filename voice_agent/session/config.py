"""Settings from the Voice Agent's ``.env``. Secret values are never printed or logged.

The Voice Live key and endpoint are ``VOICE_LIVE_API_KEY`` and ``VOICE_LIVE_ENDPOINT`` (the Foundry resource);
variables already set in the environment win over the file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]  # the Voice Agent folder
ENV_FILE = PROJECT_ROOT / ".env"
RUNS_DIR = PROJECT_ROOT / "data" / "voice_runs"
MODES = ("relay", "tool")
# relay never asks the Voice Live LLM for an answer, so a Standard-tier model is enough (billing follows the model)
DEFAULT_MODELS = {"relay": "gpt-5.6-luna", "tool": "gpt-realtime-2.1"}


class ConfigError(RuntimeError):
    """A required setting is missing or wrong; the message names the variable, never its value."""


@dataclass(frozen=True)
class Settings:
    api_key: str = field(repr=False)
    host: str                              # the Foundry resource host, e.g. name.services.ai.azure.com
    model: str = ""                        # empty: DEFAULT_MODELS[mode]
    mode: str = "relay"                    # relay: speak the agent's reply as is · tool: the model calls the agent
    api_version: str = "2026-04-10"
    transcribe_model: str = "mai-transcribe-2-streaming"  # fastest (~40-80 ms); no phrase list
    language: str = "en"
    voice: str = "en-US-Ava:DragonHDLatestNeural"
    voice_temperature: float | None = 0.8  # Azure HD voices only
    noise_reduction: str | None = "azure_deep_noise_suppression"  # None: off
    end_silence_ms: int = 900              # silence that ends an utterance (semantic end of turn)
    continue_ms: int = 1500                # an utterance without . ? ! waits this long for the rest
    barge_in: bool = False                 # True (headphones): the customer can talk over the agent
    echo_tail_ms: int = 300                # barge-in off: the mic stays closed this long after the agent's voice
    filler_after_ms: int | None = 1500     # None: no filler
    agent_url: str = "http://127.0.0.1:8765"

    @property
    def live_model(self) -> str:
        return self.model or DEFAULT_MODELS[self.mode]


def resource_host(endpoint: str) -> str:
    host = urlparse(endpoint if "://" in endpoint else f"https://{endpoint}").hostname or ""
    if not host:
        raise ConfigError("VOICE_LIVE_ENDPOINT is not a URL")
    return host


def _value(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


def _optional(value: str) -> str | None:
    """``off`` / ``none`` / ``0`` switch a feature off."""
    return None if value.lower() in {"off", "none", "0", "false"} else value


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    load_dotenv(env_file, override=False)
    key, endpoint = _value("VOICE_LIVE_API_KEY"), _value("VOICE_LIVE_ENDPOINT")
    if not key:
        raise ConfigError(f"VOICE_LIVE_API_KEY is empty in {env_file}")
    if not endpoint:
        raise ConfigError(f"VOICE_LIVE_ENDPOINT is empty in {env_file}")
    mode = _value("VOICE_LIVE_MODE", "relay").lower()
    if mode not in MODES:
        raise ConfigError("VOICE_LIVE_MODE must be relay or tool")
    temperature = _optional(_value("VOICE_LIVE_VOICE_TEMPERATURE", "0.8"))
    filler = _optional(_value("VOICE_LIVE_FILLER_AFTER_MS", "1500"))  # own name, separate from the old pipeline's
    return Settings(
        api_key=key, host=resource_host(endpoint), model=_value("VOICE_LIVE_MODEL"), mode=mode,
        api_version=_value("VOICE_LIVE_API_VERSION", "2026-04-10"),
        transcribe_model=_value("VOICE_LIVE_TRANSCRIBE", "mai-transcribe-2-streaming"),
        language=_value("VOICE_LIVE_LANGUAGE", "en"),
        voice=_value("VOICE_LIVE_VOICE", "en-US-Ava:DragonHDLatestNeural"),
        voice_temperature=float(temperature) if temperature else None,
        noise_reduction=_optional(_value("VOICE_LIVE_NOISE_REDUCTION", "azure_deep_noise_suppression")),
        end_silence_ms=int(_value("VOICE_LIVE_END_SILENCE_MS", "900")),
        continue_ms=int(_value("VOICE_LIVE_CONTINUE_MS", "1500")),
        barge_in=_value("VOICE_LIVE_BARGE_IN", "false").lower() in {"1", "true", "yes", "on"},
        echo_tail_ms=int(_value("VOICE_LIVE_ECHO_TAIL_MS", "300")),
        filler_after_ms=int(filler) if filler else None,
        agent_url=_value("MENU_AGENT_URL", "http://127.0.0.1:8765").rstrip("/"),
    )


def describe(settings: Settings) -> list[str]:
    return [f"key: {'set' if settings.api_key else 'missing'}", f"resource: {settings.host}",
            f"model: {settings.live_model} ({settings.mode})", f"ears: {settings.transcribe_model}",
            f"voice: {settings.voice}",
            f"end of turn: {settings.end_silence_ms} ms (+{settings.continue_ms} ms if unfinished)", f"barge-in: {'on' if settings.barge_in else 'off (mic closed while the agent speaks)'}",
            f"filler: {f'after {settings.filler_after_ms} ms' if settings.filler_after_ms is not None else 'off'}",
            f"agent: {settings.agent_url}"]
