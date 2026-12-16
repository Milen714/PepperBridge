"""Local Cactus Whistle (STT) + Needle 3 (1-shot tool router) for kiosk standby."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("pi-kiosk.decision")

_BARE_AGREEMENT_PATTERN = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|yup|sure|ok|okay|alright|well)[,.!? ]+)*"
    r"(?:yes|yeah|yep|yup|sure|ok|okay|alright|please|yes[, ]+please|"
    r"yeah[, ]+sure|sure thing|of course|sounds good|go ahead|"
    r"let(?:'s| us) (?:talk|chat|start(?: a| the)?(?: chat| conversation)?|begin|go)|"
    r"start(?: a| the)? (?:chat|conversation)|"
    r"i(?:'d| would) love to|why not)"
    r"(?:[,.!? ]+(?:pepper|please|sure|thanks|thank you))*[.!? ]*$",
    re.IGNORECASE,
)

_IGNORED_TRANSCRIPTS = frozenset({"", ".", "..", "...", "you", "uh", "um", "hmm"})
_NO_OP_TOOLS = frozenset({"ignore_unrelated"})


@dataclass(frozen=True)
class KioskDecision:
    tool: str
    transcript: str
    confidence: float
    initial_utterance: str = ""


def clean_transcript(transcript: str) -> str:
    """Trim whitespace and stray outer quotes that Whistle sometimes emits."""
    cleaned = (transcript or "").strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def is_bare_agreement(transcript: str) -> bool:
    """Return True when the utterance is purely agreeing to start chatting."""
    cleaned = clean_transcript(transcript)
    return bool(cleaned and _BARE_AGREEMENT_PATTERN.fullmatch(cleaned))


def is_substantive_opening_utterance(transcript: str) -> bool:
    """Return True when the visitor asked a real question/topic rather than a bare 'yes'."""
    cleaned = clean_transcript(transcript)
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
        confidence_threshold: float = 0.38,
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
            @cactus.tool(
                triggers=[
                    "hi",
                    "hello",
                    "hey",
                    "hey pepper",
                    "hi pepper",
                    "hello pepper",
                    "good morning",
                    "good afternoon",
                    "good evening",
                    "wave",
                    "can you wave",
                ]
            )
            def greet_visitor():
                """Wave and greet when a visitor says hi, hello, good morning/afternoon/evening, or asks Pepper to wave."""
                return {"action": "greet_visitor"}

            @cactus.tool(
                triggers=[
                    "who are you",
                    "who's are you",
                    "what are you",
                    "what can you do",
                    "what is your name",
                    "introduce yourself",
                    "tell me about yourself",
                    "about yourself",
                ]
            )
            def introduce_pepper():
                """Introduce Pepper when the visitor asks who or what Pepper is, what Pepper can do, or to tell about itself."""
                return {"action": "introduce_pepper"}

            @cactus.tool(
                triggers=[
                    "yes",
                    "yeah",
                    "sure",
                    "let's talk",
                    "let's chat",
                    "start conversation",
                    "start a conversation",
                    "ai",
                    "artificial intelligence",
                    "ethics",
                    "eu ai act",
                    "privacy",
                    "robots",
                    "technology",
                    "replace jobs",
                    "machine learning",
                ]
            )
            def start_conversation():
                """Start a conversation when the visitor agrees to chat or asks a question about AI, artificial intelligence, ethics, privacy, jobs, or EU policy."""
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
                    "have to go",
                ]
            )
            def decline_and_goodbye():
                """Politely say goodbye when the visitor declines to chat, is just looking, or says goodbye."""
                return {"action": "decline_and_goodbye"}

            @cactus.tool(
                triggers=[
                    "coffee",
                    "meeting",
                    "jacket",
                    "lunch",
                    "phone",
                    "charger",
                    "weather",
                    "where did i leave",
                ]
            )
            def ignore_unrelated():
                """Ignore unrelated side conversation, casual chatter between other people, or off-topic remarks not about Pepper or AI."""
                return {"action": "ignore_unrelated"}

            self._agent = cactus.Needle(
                tools=[
                    greet_visitor,
                    introduce_pepper,
                    start_conversation,
                    decline_and_goodbye,
                    ignore_unrelated,
                ],
                stateless=True,
            )

    def close(self) -> None:
        if self._agent is not None and hasattr(self._agent, "close"):
            self._agent.close()

    def decide_from_audio(self, audio_float32) -> KioskDecision | None:
        self.load()
        samples = (
            audio_float32.tolist()
            if hasattr(audio_float32, "tolist")
            else audio_float32
        )
        result = self._transcribe_fn(samples, language=self.language)
        transcript = (
            clean_transcript(result.get("text") or "")
            if isinstance(result, dict)
            else ""
        )
        log.info("Whistle heard: %r", transcript)
        return self.decide_from_transcript(transcript)

    def decide_from_transcript(self, transcript: str) -> KioskDecision | None:
        cleaned = clean_transcript(transcript)
        if cleaned.lower() in _IGNORED_TRANSCRIPTS or len(cleaned) < 2:
            return None

        self.load()
        response = self._agent.complete(cleaned)
        if not isinstance(response, dict):
            return None

        confidence = float(response.get("confidence") or 0.0)
        calls = response.get("function_calls") or []
        tool_name = calls[0].get("name") if calls else None

        # Very short agreements ("Yes.", "Yes, please.") can have lower raw Needle
        # confidence even when correctly routed to start_conversation.
        if tool_name == "start_conversation" and is_bare_agreement(cleaned):
            return KioskDecision(
                tool="start_conversation",
                transcript=cleaned,
                confidence=round(confidence, 4),
                initial_utterance="",
            )

        if not tool_name or tool_name in _NO_OP_TOOLS or confidence < self.confidence_threshold:
            log.info(
                "Ignored utterance %r (tool=%s, confidence=%.3f, threshold=%.2f)",
                cleaned,
                tool_name,
                confidence,
                self.confidence_threshold,
            )
            return None

        if not isinstance(tool_name, str):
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
