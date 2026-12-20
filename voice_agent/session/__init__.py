"""Voice session: Voice Live API (one WebSocket for ears, turn-taking and voice) with the Menu Agent as brain.

    microphone → Voice Live (noise suppression, echo cancellation, semantic end of turn, mai-transcribe-2)
               → Menu Agent /chat (LangGraph, unchanged) → spoken text → Voice Live voice → speaker

``relay`` mode speaks the agent's reply word for word (no Voice Live LLM); ``tool`` mode lets
gpt-realtime-2.1 call the agent as a tool. Agent client, normalizer, spoken text, context words and
recordings come from ``kit/``, through ``shared.py``.
"""
