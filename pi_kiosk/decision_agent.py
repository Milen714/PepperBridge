"""Local Cactus Whistle (STT) + Needle 3 (1-shot tool router) for kiosk standby."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("pi-kiosk.decision")

_BARE_AGREEMENT_PATTERN = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|yup|sure|ok|okay|alright|well)\s+)*"
    r"(?:yes|yeah|yep|yup|sure|ok|okay|alright|please|yes\s+please|"
    r"yeah\s+sure|sure\s+thing|of\s+course|sounds\s+good|go\s+ahead|"
    r"let(?:'s| us)\s+(?:talk|chat|start(?:\s+a|\s+the)?(?:\s+chat|\s+conversation)?|begin|go)|"
    r"start(?:\s+a|\s+the)?\s+(?:chat|conversation)|"
    r"i(?:'d| would)\s+love\s+to|why\s+not)"
    r"(?:\s+(?:pepper|please|sure|thanks|thank\s+you))*\s*$",
    re.IGNORECASE,
)

# High-precision patterns for unambiguous standby intents where tiny local models
# can otherwise drift (e.g. "Who are you again?" or "No, thank you." -> start_conversation).
_INTRODUCE_PATTERN = re.compile(
    r"(?:"
    r"\bwho(?:'s| is| are)?\s+(?:are\s+)?you\b"
    r"|\bwhat\s+are\s+you\b"
    r"|\bwhat(?:'s| is)\s+your\s+name\b"
    r"|\bwhat\s+can\s+you\s+do\b"
    r"|\bintroduce\s+yourself\b"
    r"|\btell\s+me\s+about\s+yourself\b"
    r"|\b(?:repeat\s+that|say\s+that\s+again)\b"
    r")",
    re.IGNORECASE,
)

_GREET_PATTERN = re.compile(
    r"^\s*(?:(?:hi|hello|hey|good\s+morning|good\s+afternoon|good\s+evening)"
    r"(?:\s+(?:there|pepper|robot|buddy))*|"
    r"(?:(?:hey|hi|hello|please)\s+)*"
    r"(?:can|could|would|will)\s+you\s+(?:please\s+)?wave(?:\s+at\s+me|\s+hello|\s+hi)?)"
    r"\s*$",
    re.IGNORECASE,
)

_DECLINE_PATTERN = re.compile(
    r"^\s*(?:(?:ok|okay|alright|well|thanks|thank\s+you|sorry)\s+)*"
    r"(?:no|nope|nah|no\s+thanks|no\s+thank\s+you|"
    r"not\s+(?:right\s+)?now|not\s+interested|maybe\s+(?:later|next\s+time)|"
    r"(?:no\s+)?i(?:'m| am)\s+(?:good|fine|okay|ok|busy|just\s+looking(?:\s+around)?)|"
    r"just\s+looking(?:\s+around)?|"
    r"(?:no\s+)?i\s+(?:have\s+to|gotta|need\s+to|should)\s+go|"
    r"bye|goodbye|bye\s+bye|see\s+you(?:\s+later)?)"
    r"(?:\s+(?:thanks|thank\s+you|pepper|bye|goodbye|"
    r"i(?:'m| am)\s+(?:good|fine|just\s+looking(?:\s+around)?)|"
    r"i\s+(?:have\s+to|gotta|need\s+to|should)\s+go))*\s*$",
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


def normalize_for_matching(transcript: str) -> str:
    """Collapse punctuation (commas, periods, exclamation/question marks) into spaces."""
    cleaned = clean_transcript(transcript)
    return re.sub(r"\s+", " ", re.sub(r"[,.;!?]+", " ", cleaned)).strip()


def is_bare_agreement(transcript: str) -> bool:
    """Return True when the utterance is purely agreeing to start chatting."""
    normalized = normalize_for_matching(transcript)
    return bool(normalized and _BARE_AGREEMENT_PATTERN.fullmatch(normalized))


def is_substantive_opening_utterance(transcript: str) -> bool:
    """Return True when the visitor asked a real question/topic rather than a bare 'yes'."""
    normalized = normalize_for_matching(transcript)
    if not normalized:
        return False
    if _BARE_AGREEMENT_PATTERN.fullmatch(normalized):
        return False
    words = [w for w in normalized.split() if any(ch.isalnum() for ch in w)]
    return len(words) >= 2


def match_direct_intent(transcript: str) -> KioskDecision | None:
    """Resolve clear, unambiguous standby intents before falling back to Needle 3."""
    cleaned = clean_transcript(transcript)
    normalized = normalize_for_matching(cleaned)
    if not normalized:
        return None
    if _INTRODUCE_PATTERN.search(normalized):
        return KioskDecision(tool="introduce_pepper", transcript=cleaned, confidence=1.0)
    if _DECLINE_PATTERN.fullmatch(normalized):
        return KioskDecision(tool="decline_and_goodbye", transcript=cleaned, confidence=1.0)
    if _GREET_PATTERN.fullmatch(normalized):
        return KioskDecision(tool="greet_visitor", transcript=cleaned, confidence=1.0)
    if _BARE_AGREEMENT_PATTERN.fullmatch(normalized):
        return KioskDecision(
            tool="start_conversation",
            transcript=cleaned,
            confidence=1.0,
            initial_utterance="",
        )
    return None


class KioskDecisionAgent:
    """Transcribe visitor speech via Whistle and route intent via direct rules + Needle 3."""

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
                    "who are you again",
                    "who's are you",
                    "what are you",
                    "what can you do",
                    "what is your name",
                    "introduce yourself",
                    "tell me about yourself",
                    "repeat that",
                ]
            )
            def introduce_pepper():
                """Introduce Pepper as the Ethical Companion when asked who or what Pepper is, its name, or to repeat its introduction."""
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
                """Start an AI chat session when the visitor agrees to talk or mentions AI, artificial intelligence, ethics, privacy, jobs, or EU policy."""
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
                    "a little",
                    "wait a second",
                    "excuse me",
                ]
            )
            def ignore_unrelated():
                """Ignore casual side conversation, unclear fragments, or off-topic remarks not about Pepper or AI."""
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

        direct = match_direct_intent(cleaned)
        if direct is not None:
            return direct

        self.load()
        response = self._agent.complete(cleaned)
        if not isinstance(response, dict):
            return None

        confidence = float(response.get("confidence") or 0.0)
        calls = response.get("function_calls") or []
        tool_name = calls[0].get("name") if calls else None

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
