"""
jarvis.io — channel boundary.  v1 is text only.

A future voice channel plugs in here without touching routing or tools::

    microphone → ASR (speech_to_text) → respond_text → TTS (text_to_speech)

No speech stack is implemented; the hooks below raise until one is configured.
"""
from __future__ import annotations

from jarvis.service import ask


def respond_text(user, text: str, use_llm: bool = True) -> dict:
    return ask(user, text, use_llm=use_llm)


def speech_to_text(audio: bytes) -> str:  # pragma: no cover — future channel
    raise NotImplementedError("No ASR backend is configured (voice is future work).")


def text_to_speech(text: str) -> bytes:  # pragma: no cover — future channel
    raise NotImplementedError("No TTS backend is configured (voice is future work).")
