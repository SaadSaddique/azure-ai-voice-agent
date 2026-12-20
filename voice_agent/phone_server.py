"""Phone calls on their own: the Twilio endpoints in a small FastAPI app, next to the Menu Agent.

Each call hears and speaks through Voice Live and sends every turn to the Menu Agent's ``/chat`` API over HTTP
(``MENU_AGENT_URL``), so the voice service needs no access to the Menu Agent's code or data.

    python -m voice_agent.phone_server            # port 8780 (VOICE_PHONE_PORT to change it)
"""

from __future__ import annotations

import os

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI

from .session.config import ENV_FILE
from .transports.twilio import create_router

load_dotenv(ENV_FILE, override=False)

app = FastAPI(title="Voice Agent")
app.include_router(create_router())


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def main() -> None:
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("VOICE_PHONE_PORT", "8780")), proxy_headers=True,
                forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
