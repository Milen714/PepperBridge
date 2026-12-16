"""Local Cactus Whistle (STT) + Needle 3 (1-shot tool router) for kiosk standby."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("pi-kiosk.decision")

_BARE_AGREEMENT_PATTERN = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|yup|sure|ok|okay|alright|well)[, ]+)*"
    r"(?:yes|yeah|yep|yup|sure|ok|okay|alright|please|yes please|"
    r"yeah sure|sure thing|of course|sounds good|go ahead|"
    r"let(?:'s| us) (?:talk|chat|start|begin|go)|"
    r"start(?: a| the)? (?:chat|conversation)|"
    r"i(?:'d| would) love to|why not)"
    r"(?:[, ]+(?:pepper|please|sure|thanks|thank you))*[.!? ]*$",
    re.IGNORECASE,
)

_IGNORED_TRANSCRIPTS = frozenset({"", ".", "..", "...", "you", "uh", "um", "hmm"})


@dataclass(frozen=True)
class KioskDecision:
    tool: str
    transcript: str
    confidence: float
    initial_utterance: str = ""


def is_substantive_opening_utterance(transcript: str) -> bool:
    """Return True when the visitor asked a real question/topic rather than a bare 'yes'."""
    cleaned = transcript.strip()
    if not cleaned:
        return False
    if _BARE_AGREEMENT_PATTERN.fullmatch(cleaned):
        return False
    words = [w for w in re.split(r"\s+", cleaned) if any(ch.isalnum() for ch in w)]
    return len(words) >= 2


class KioskDecisionAgent:
    """Transcribe visitor speech via Whistle and route intent via Needle 3."""

    def __init__(
        self,
        *,
        language: str | None = "en",
        confidence_threshold: float = 0.35,
        transcribe_fn: Any | None = None,
        needle_agent: Any | None = None,
    ) -> None:
        self.language = (language or "").strip() or None
        self.confidence_threshold = float(confidence_threshold)
        self._transcribe_fn = transcribe_fn
        self._agent = needle_agent

    def load(self) -> None:
        """Eagerly load Cactus Whistle + Needle 3 models."""
        if self._transcribe_fn is not None and self._agent is not None:
            return
        import cactus

        if self._transcribe_fn is None:
            self._transcribe_fn = cactus.transcribe

        if self._agent is None:
            @cactus.tool(triggers=["hi", "hello", "hey pepper", "good morning", "wave"])
            def greet_visitor():
                """Wave and say hello when the visitor greets Pepper."""
                return {"action": "greet_visitor"}

            @cactus.tool(
                triggers=[
                    "who are you",
                    "what are you",
                    "what can you do",
                    "introduce yourself",
                ]
            )
            def introduce_pepper():
                """Introduce Pepper and ask if the visitor wants to chat about AI."""
                return {"action": "introduce_pepper"}

            @cactus.tool(
                triggers=[
                    "yes",
                    "sure",
                    "let's talk",
                    "start conversation",
                    "what is",
                    "tell me about",
                    "ai",
                    "ethics",
                    "eu ai act",
                ]
            )
            def start_conversation():
                """Start a conversation when the visitor agrees to chat or asks a question about AI, ethics, or policy."""
                return {"action": "start_conversation"}

            @cactus.tool(
                triggers=[
                    "no thanks",
                    "no thank you",
                    "not now",
                    "maybe later",
                    "bye",
                    "goodbye",
                    "just looking",
                ]
            )
            def decline_and_goodbye():
                """Politely say goodbye when the visitor declines to chat or leaves."""
                return {"action": "decline_and_goodbye"}

            self._agent = cactus.Needle(
                tools=[
                    greet_visitor,
                    introduce_pepper,
                    start_conversation,
                    decline_and_goodbye,
                ],
                stateless=True,
            )

    def close(self) -> None:
        if self._agent is not None and hasattr(self._agent, "close"):
            self._agent.close()

    def decide_from_audio(self, audio_float32) -> KioskDecision | None:
        self.load()
        samples = audio_float32.tolist() if hasattr(audio_float32, "tolist") else audio_float32
        result = self._transcribe_fn(samples, language=self.language)
        transcript = (result.get("text") or "").strip() if isinstance(result, dict) else ""
        log.info("Whistle heard: %r", transcript)
        return self.decide_from_transcript(transcript)

    def decide_from_transcript(self, transcript: str) -> KioskDecision | None:
        cleaned = (transcript or "").strip()
        if cleaned.lower() in _IGNORED_TRANSCRIPTS or len(cleaned) < 2:
            return None

        self.load()
        response = self._agent.complete(cleaned)
        if not isinstance(response, dict):
            return None

        confidence = float(response.get("confidence") or 0.0)
        calls = response.get("function_calls") or []
        if not calls or confidence < self.confidence_threshold:
            log.info(
                "Ignored utterance %r (confidence=%.3f < %.2f, calls=%s)",
                cleaned,
                confidence,
                self.confidence_threshold,
                [c.get("name") for c in calls],
            )
            return None

        tool_name = calls[0].get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return None

        initial_utterance = (
            cleaned
            if tool_name == "start_conversation"
            and is_substantive_opening_utterance(cleaned)
            else ""
        )
        return KioskDecision(
            tool=tool_name,
            transcript=cleaned,
            confidence=round(confidence, 4),
            initial_utterance=initial_utterance,
        )
