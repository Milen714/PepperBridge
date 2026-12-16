"""Local Cactus Whistle speech-to-text wrapper for kiosk standby."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("pi-kiosk.stt")

_IGNORED_TRANSCRIPTS = frozenset({"", ".", "..", "...", "uh", "um", "hmm"})


def clean_transcript(transcript: str) -> str:
    """Trim whitespace and stray outer quotes that Whistle sometimes emits."""
    cleaned = (transcript or "").strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


class WhistleTranscriber:
    """Transcribe 16 kHz mono float32 utterances locally on Pi 5 using Cactus Whistle."""

    def __init__(
        self,
        *,
        language: str | None = "en",
        transcribe_fn: Any | None = None,
    ) -> None:
        self.language = (language or "").strip() or None
        self._transcribe_fn = transcribe_fn

    def load(self) -> None:
        if self._transcribe_fn is not None:
            return
        import cactus

        self._transcribe_fn = cactus.transcribe

    def transcribe(self, audio_float32) -> str | None:
        self.load()
        samples = (
            audio_float32.tolist()
            if hasattr(audio_float32, "tolist")
            else audio_float32
        )
        result = self._transcribe_fn(samples, language=self.language)
        cleaned = (
            clean_transcript(result.get("text") or "")
            if isinstance(result, dict)
            else ""
        )
        if cleaned.lower() in _IGNORED_TRANSCRIPTS or len(cleaned) < 2:
            return None
        log.info("Whistle heard: %r", cleaned)
        return cleaned
