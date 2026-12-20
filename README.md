# AI-Powered Voice Ordering & Booking Agent

Real-time voice for the [Menu Agent](../Menu_Agent/README.md). Customers can place a catering order by talking,
on a phone call or from the web chat, instead of typing. The Voice Agent listens and speaks; the Menu Agent
decides what to say. Every call follows the same ordering flow, checks and pricing as the web chat and WhatsApp.

---

## Contents

- [The problem it solves](#the-problem-it-solves)
- [Ways to talk to the agent](#ways-to-talk-to-the-agent)
- [What a call looks like](#what-a-call-looks-like)
- [Features](#features)
- [Architecture](#architecture)
- [How one spoken turn works](#how-one-spoken-turn-works)
- [Conversation modes](#conversation-modes)
- [Project structure](#project-structure)
- [Endpoints and protocols](#endpoints-and-protocols)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Running with the Menu Agent](#running-with-the-menu-agent)
- [Call review and tuning](#call-review-and-tuning)
- [Security and privacy](#security-and-privacy)
- [Tech stack](#tech-stack)

---

## The problem it solves

Many customers would rather call than type, especially on a phone or when the order is simple. A voice agent
for ordering has to do more than speech-to-text: it must know when the caller has finished speaking, cope with
pauses and corrections, read prices, dates and email addresses back clearly, never talk over itself, and still
produce an order as correct as one typed in a chat.

The Voice Agent solves this by keeping the two jobs apart:

- **The Voice Agent** handles audio: hearing, turn-taking, transcription, noise suppression, and speaking.
- **The Menu Agent** handles the order: understanding, recommendations, validation, pricing and confirmation.

So voice adds a channel without adding a second, less reliable "brain".

## Ways to talk to the agent

| Way | Who uses it | How it connects |
|---|---|---|
| **Phone call** | Customers who dial the business's number, or ask to be called back | Twilio Media Streams → Voice Agent → Menu Agent |
| **Web chat voice** | Customers on the web chat: a mic button to dictate one message, a call button for a hands-free call | Browser WebSocket → Voice Agent → the page's own `/chat` session |
| **Terminal call** | Developers testing and tuning the voice experience with a microphone | Local audio → Voice Agent → Menu Agent |

A phone call can also be **linked to the caller's WhatsApp chat** (when the Voice Agent runs inside the Menu
Agent): the caller confirms it is them, and the order fills in on WhatsApp live while they talk. When the call
ends, the chat carries on from the same step.

## What a call looks like

> **Agent:** Hello, this is the catering ordering line. I can help you order a menu for your event. What's the
> occasion?
> **Caller:** It's a birthday party, about twenty five people, on the twentieth.
> **Agent:** Lovely. What time will you be eating?
> **Caller:** Around seven in the evening… actually make it half past six.
> **Agent:** Got it, 6:30 pm. Here are three menus that suit 25 guests …
> **Caller:** The first one please. How much is that?
> **Agent:** One moment. … For 25 guests that comes to …

The caller's words are sent to the Menu Agent as one turn, the reply comes back worded for speech (no tables, no
long lists, prices and dates said naturally), and the Voice Agent speaks it.

## Features

**Listening**
- Semantic end-of-turn detection: the agent waits for the caller to finish a thought, not just for silence.
- Unfinished sentences (no closing punctuation in the transcript) wait a little longer for the rest, and speech
  that continues before the reply is sent joins the same turn.
- Noise suppression and echo cancellation; a hesitation alone ("um") is not sent as a turn.
- Phrase hints for the current step (menu names, dates, numbers) to improve recognition.

**Speaking**
- High-quality neural voices, with configurable voice and temperature.
- A short filler ("One moment.") when the Menu Agent takes longer than a set time, so the line never goes quiet.
- Replies are adapted for speech: lists shortened, repeated prices dropped, codes and symbols turned into words.
- No talking over itself: by default the microphone is muted while the agent speaks (barge-in can be enabled for
  headsets).

**Spoken-input normalisation**
- Email addresses ("alex at the rate gmail dot com" → `alex@gmail.com`), phone numbers and digits said as words
  are turned into the form the Menu Agent expects.

**Phone**
- Inbound calls to a Twilio number and outbound callbacks.
- Twilio request-signature validation and one-time stream tickets for the audio WebSocket.
- Callbacks have a maximum call length and optional answering-machine detection; the Menu Agent adds country,
  cooldown and daily limits.
- The call hangs up by itself after the order is confirmed and the goodbye is spoken.

**Review**
- Every call is recorded with its timings (time to first word, agent time, speech time) and a review page
  for listening back turn by turn.

## Architecture

```
  ┌──────────────┐     ┌───────────────────────┐
  │ Phone caller │     │ Web chat (voice.js)   │
  └──────┬───────┘     └──────────┬────────────┘
         │ Twilio (μ-law 8 kHz)   │ WebSocket (PCM16 24 kHz)
         ▼                        ▼
  ┌─────────────────────────────────────────────┐        ┌───────────────────────┐
  │ Voice Agent                                 │◄──────►│ Voice Live (Azure AI) │
  │  transports: twilio/ · browser              │  WS    │ hear · transcribe ·   │
  │  session: turns, fillers, normalisation,    │        │ speak                 │
  │           recording                         │        └───────────────────────┘
  └──────────────────────┬──────────────────────┘
                         │ POST /chat  (or in-process when linked to WhatsApp)
                         ▼
               ┌───────────────────┐
               │    Menu Agent     │  understanding · rules · pricing · order
               └───────────────────┘
```

- **Voice Live** (Azure AI Foundry) does the speech work over one WebSocket per call: voice activity detection,
  semantic end of turn, transcription, noise suppression, echo cancellation and text-to-speech.
- **Transports** adapt audio and control messages for each way of talking (Twilio Media Streams, the browser).
- **The session layer** runs the call loop: collects a turn, calls the Menu Agent, speaks the reply, records it.
- **The Menu Agent** is reached over HTTP (`MENU_AGENT_URL`), so the Voice Agent needs no access to its code or
  data, and can run and scale on its own.

## How one spoken turn works

```
caller speaks
  → Voice Live: speech started … speech stopped … transcription completed
  → more speech within the wait joins the same turn
  → normalise (emails, numbers)                     voice_agent/session/kit/normalize.py
  → Menu Agent /chat                                voice_agent/session/kit/agent_client.py
       (slow? speak a filler first)
  → reply adapted for speech                        voice_agent/session/kit/spoken.py
  → Voice Live speaks the exact text (no model generation)
  → listen again once the agent's voice has finished
```

The phone transport converts Twilio's 8 kHz μ-law audio to and from the 24 kHz PCM16 that Voice Live uses.

## Conversation modes

| Mode | How it works | When to use |
|---|---|---|
| `relay` (default) | Each transcript goes to the Menu Agent; its reply is spoken word for word. Voice Live generates nothing. | Production: what is said is exactly what the ordering agent decided. |
| `tool` | A realtime voice model hears the caller and must call the Menu Agent as a tool every turn, then reads the result aloud. | Experiments: more natural phrasing, but the wording can drift from the agent's. |

## Project structure

```
Voice Agent/
├── voice_agent/
│   ├── phone_server.py          standalone app for phone calls (Twilio endpoints + /health)
│   ├── session/
│   │   ├── call.py              the call loop: turns, fillers, barge-in, replies
│   │   ├── voice_call.py        terminal call (microphone and speaker) with timings
│   │   ├── connection.py        Voice Live WebSocket connection
│   │   ├── protocol.py          Voice Live session and response messages (relay and tool modes)
│   │   ├── prompts.py           versioned prompts for tool mode
│   │   ├── config.py            settings from the environment
│   │   ├── audio.py             local audio input/output
│   │   └── kit/                 agent client, normalisation, spoken wording, phrase hints,
│   │                            recorder and review page
│   └── transports/
│       ├── browser.py           bridge between a browser call and Voice Live
│       ├── browser_server.py    WebSocket server for the web chat (port 8770)
│       └── twilio/              phone calls: routes, media stream, audio conversion,
│                                signatures and tickets, outbound calls, settings
├── web/voice.js                 the web chat's mic and call buttons
├── pyproject.toml
├── requirements.txt
└── .env.example
```

## Endpoints and protocols

### Phone (`voice_agent/transports/twilio/`)

| Endpoint | Purpose |
|---|---|
| `POST /voice/twilio` | TwiML for every call; connects the call to the media stream with a one-time ticket |
| `WS /voice/twilio/stream` | The call's audio (Twilio Media Streams) |
| `POST /voice/twilio/status` | How an outbound callback ended (answered, busy, no answer, failed) |
| `GET /voice/twilio/token` | Voice SDK token for a browser test call (development, local only) |
| `WS /voice/twilio/page` | The chat page's side of a browser test call (development, local only) |
| `POST /voice/twilio/call-me` | Ring a test phone (development, local only) |
| `GET /health` | Health check (standalone phone server) |

### Web chat (`ws://<host>:8770/voice`)

The page sends PCM16 24 kHz audio while a turn is open, plus small JSON messages (`listen`, `stop`, `speak`,
`filler`, `cancel`). The server answers with audio and `ready`, `partial`, `heard`, `spoken` and `error`
messages. The page itself keeps talking to the Menu Agent's `/chat`, so cards, forms and the order panel stay in
sync whether the customer speaks, types or clicks.

## Getting started

Requirements: Python 3.12+, an Azure AI Foundry resource with Voice Live, and a running Menu Agent.

```bash
cd "Voice Agent"
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt          # or: pip install -e ".[terminal]"
cp .env.example .env                     # VOICE_LIVE_API_KEY, VOICE_LIVE_ENDPOINT, MENU_AGENT_URL
```

Then start the way you want to talk:

```bash
python -m voice_agent.session.voice_call                # terminal call with your microphone
python -m voice_agent.session.voice_call --typed        # type your side, hear the agent
python -m voice_agent.session.voice_call --mode tool    # try tool mode
python -m voice_agent.transports.browser_server         # voice for the web chat (port 8770)
python -m voice_agent.phone_server                      # phone calls through Twilio (port 8780)
```

For phone calls, expose the phone server on a public `https://` address, set `VOICE_PUBLIC_URL` to it, and
point the Twilio number's voice webhook at `https://<address>/voice/twilio`.

## Configuration

All settings come from the environment; see `.env.example`.

| Setting | Default | Meaning |
|---|---|---|
| `VOICE_LIVE_API_KEY`, `VOICE_LIVE_ENDPOINT` | | Voice Live resource |
| `VOICE_LIVE_MODE` | `relay` | `relay` or `tool` |
| `VOICE_LIVE_LANGUAGE` | `en` | Recognition language |
| `VOICE_LIVE_VOICE` | an English neural HD voice | Speaking voice |
| `VOICE_LIVE_VOICE_TEMPERATURE` | `0.8` | Voice expressiveness (HD voices; `off` to disable) |
| `VOICE_LIVE_TRANSCRIBE` | a streaming transcription model | Transcription model |
| `VOICE_LIVE_NOISE_REDUCTION` | deep noise suppression | `off` to disable |
| `VOICE_LIVE_END_SILENCE_MS` | `900` | Silence that ends an utterance |
| `VOICE_LIVE_CONTINUE_MS` | `1500` | Extra wait for an unfinished sentence |
| `VOICE_LIVE_BARGE_IN` | `false` | Let the caller talk over the agent (headsets) |
| `VOICE_LIVE_ECHO_TAIL_MS` | `300` | Microphone stays closed this long after the agent speaks |
| `VOICE_LIVE_FILLER_AFTER_MS` | `1500` | Speak a filler when the reply is slower (`off`: never) |
| `MENU_AGENT_URL` | `http://127.0.0.1:8765` | Where the Menu Agent runs |
| `MENU_AGENT_BUSINESS_NAME` | | Business name used in tool-mode prompts |
| `TWILIO_*`, `VOICE_PUBLIC_URL` | | Phone calls (account, auth token, number, public address) |
| `TWILIO_DEV_PHONE`, `TWILIO_TEST_NUMBERS` | off | Development-only browser calls and "call me" |
| `VOICE_PHONE_PORT` | `8780` | Port of the standalone phone server |

## Running with the Menu Agent

There are two ways to deploy voice:

1. **Separate service (default).** Run the Voice Agent next to the Menu Agent and set `MENU_AGENT_URL`. Every
   turn goes through the Menu Agent's public `/chat` API. Simple to deploy and scale on its own.
2. **Inside the Menu Agent.** Put this folder on the Menu Agent's Python path (`pip install -e .`). The Menu
   Agent then mounts `/voice/twilio/*` itself and runs each call in-process, which allows a call to be linked to
   the caller's WhatsApp conversation and WhatsApp customers to ask for a callback.

For web chat voice, copy `web/voice.js` into the Menu Agent's `frontend/` folder and run the browser server; the
chat page then shows its mic and call buttons.

## Call review and tuning

Every call is saved under `data/voice_runs/<call>/` (phone, web and terminal calls alike):

- the caller's and the agent's audio for every turn (WAV),
- `turns.jsonl` with what was heard, what was sent, the reply and the timings,
- `review.html`, a page to listen back turn by turn with the timings beside each turn.

The terminal call prints a timing summary per turn. Use these to tune `VOICE_LIVE_END_SILENCE_MS`,
`VOICE_LIVE_CONTINUE_MS` and the filler delay for your callers and network.

## Security and privacy

- The Voice Live key stays on the server; the browser never sees it.
- Twilio requests are checked against Twilio's signature (HMAC-SHA1 over the public URL), and the media stream
  only accepts a one-time ticket issued for that call.
- Development endpoints (browser test token, "call me") answer only on the local machine and only when enabled.
- Outbound calls have a maximum length; calling limits (countries, cooldown, daily maximum) are enforced by the
  Menu Agent.
- **Recordings contain customers' voices and personal details.** Keep `data/` out of version control (it is in
  `.gitignore`), store it on protected storage, set a retention period, and tell callers when calls are recorded.
- Secrets come from the environment; `.env` is never committed.

## Tech stack

Python · Azure AI Voice Live · Twilio Programmable Voice and Media Streams · FastAPI · WebSockets · NumPy ·
httpx · Web Audio API (AudioWorklet)
