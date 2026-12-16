import importlib.util
import os
import sys
import threading
import types
import unittest

import numpy as np

from bridge.protocol import decode_json, recv_frame, send_frame
from bridge.server import PepperBridge
from pepper.activity import ActivityCoordinator
from pepper.capabilities.animation import AnimationCapability
from pepper.capabilities.speech import SpeechCapability
from pi_kiosk.decision_agent import (
    KioskDecisionAgent,
    is_substantive_opening_utterance,
)
from pi_kiosk.vad import FRAME_SAMPLES, SpeechSegmenter
from pi_kiosk.zone_tracker import ZoneTracker


def _load_presence_sensor_class():
    # Stub aio_ld2410 so unit tests run anywhere without serial dependencies.
    fake_models = types.ModuleType("aio_ld2410.models")

    class FakeTargetStatus:
        NO_TARGET = 0
        MOVING = 1
        STATIONARY = 2
        MOVING_AND_STATIONARY = 3

        def __init__(self, value, name):
            self.value = value
            self.name = name

        def __eq__(self, other):
            return self.value == getattr(other, "value", other)

    FakeTargetStatus.NO_TARGET = FakeTargetStatus(0, "NO_TARGET")
    FakeTargetStatus.MOVING = FakeTargetStatus(1, "MOVING")
    fake_models.TargetStatus = FakeTargetStatus
    fake_pkg = types.ModuleType("aio_ld2410")
    fake_pkg.LD2410 = object
    fake_pkg.models = fake_models

    sys.modules.setdefault("aio_ld2410", fake_pkg)
    sys.modules.setdefault("aio_ld2410.models", fake_models)

    path = os.path.join(
        os.path.dirname(__file__), "..", "pi_audio", "presence_sensor.py"
    )
    spec = importlib.util.spec_from_file_location("pi_audio_presence_sensor", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.PresenceSensor, FakeTargetStatus


class KioskComponentsTests(unittest.TestCase):
    def test_presence_sensor_snapshot_classifies_zones(self):
        PresenceSensor, FakeTargetStatus = _load_presence_sensor_class()
        sensor = PresenceSensor(
            max_distance_cm=180,
            hold_time_sec=2.0,
            close_distance_cm=80,
            near_distance_cm=150,
            far_distance_cm=220,
        )
        now = 1000.0
        # Override monotonic indirectly by reading real monotonic via update_from_basic(now=...)
        import time

        t = time.monotonic()
        sensor.update_from_basic(
            target_status=FakeTargetStatus.MOVING,
            detection_distance=195,
            moving_distance=195,
            stationary_distance=0,
            now=t,
        )
        snap = sensor.snapshot()
        self.assertTrue(snap["available"])
        self.assertFalse(snap["present"])  # > max_distance_cm (180)
        self.assertEqual(snap["zone"], "far")
        self.assertEqual(snap["distance_cm"], 195)

        sensor.update_from_basic(
            target_status=FakeTargetStatus.MOVING,
            detection_distance=110,
            moving_distance=110,
            stationary_distance=115,
            now=t,
        )
        snap = sensor.snapshot()
        self.assertTrue(snap["present"])
        self.assertEqual(snap["zone"], "near")

        sensor.update_from_basic(
            target_status=FakeTargetStatus.MOVING,
            detection_distance=65,
            now=t,
        )
        self.assertEqual(sensor.snapshot()["zone"], "close")

    def test_zone_tracker_dwell_cooldown_and_absent_reset(self):
        tracker = ZoneTracker(
            far_dwell_sec=1.5,
            near_dwell_sec=2.0,
            action_cooldown_sec=10.0,
            absent_reset_sec=5.0,
        )
        # Enter far at t=0 -> no immediate trigger
        self.assertIsNone(
            tracker.update({"available": True, "zone": "far", "distance_cm": 190}, now=0.0)
        )
        # Still dwelling at t=1.6 -> greets passerby
        trig1 = tracker.update(
            {"available": True, "zone": "far", "distance_cm": 185}, now=1.6
        )
        self.assertIsNotNone(trig1)
        self.assertEqual(trig1.tool, "greet_visitor")
        self.assertEqual(tracker.stage, "greeted")

        # Move to near at t=5.0 (still within 10s cooldown) -> suppressed until cooldown passes
        self.assertIsNone(
            tracker.update({"available": True, "zone": "near", "distance_cm": 115}, now=5.0)
        )
        self.assertIsNone(
            tracker.update({"available": True, "zone": "near", "distance_cm": 115}, now=8.0)
        )
        # At t=12.0 (cooldown passed and dwell >= 2s) -> introduce_pepper
        trig2 = tracker.update(
            {"available": True, "zone": "near", "distance_cm": 115}, now=12.0
        )
        self.assertIsNotNone(trig2)
        self.assertEqual(trig2.tool, "introduce_pepper")
        self.assertEqual(tracker.stage, "invited")

        # Leave for >= 5s -> resets to idle
        self.assertIsNone(
            tracker.update({"available": True, "zone": "absent", "distance_cm": None}, now=20.0)
        )
        self.assertEqual(tracker.stage, "invited")
        self.assertIsNone(
            tracker.update({"available": True, "zone": "absent", "distance_cm": None}, now=25.5)
        )
        self.assertEqual(tracker.stage, "idle")

    def test_speech_segmenter_emits_utterance_after_silence(self):
        probs = iter([0.1, 0.1, 0.9, 0.9, 0.9, 0.9, 0.9, 0.9, 0.9, 0.9, 0.9, 0.9, 0.1, 0.1, 0.1])
        seg = SpeechSegmenter(
            lambda _frame: next(probs, 0.0),
            speech_threshold=0.5,
            min_speech_ms=250.0,
            min_silence_ms=96.0,  # 3 frames
            pre_roll_frames=2,
        )
        frame = np.zeros(FRAME_SAMPLES, dtype=np.float32)
        emitted = None
        for _ in range(16):
            emitted = seg.feed_frame(frame)
            if emitted is not None:
                break
        self.assertIsNotNone(emitted)
        # 2 pre-roll + 10 speech + 3 silence = 15 frames
        self.assertEqual(len(emitted), 15 * FRAME_SAMPLES)

    def test_decision_agent_filters_low_confidence_and_detects_opening_questions(self):
        self.assertFalse(is_substantive_opening_utterance("Yes please"))
        self.assertFalse(is_substantive_opening_utterance('"Yes, sure. Let\'s talk."'))
        self.assertFalse(
            is_substantive_opening_utterance("Okay, let's start a conversation.")
        )
        self.assertTrue(is_substantive_opening_utterance("What is the EU AI Act?"))

        class StubNeedle:
            def __init__(self, mapping):
                self.mapping = mapping

            def complete(self, text):
                return self.mapping[text]

        needle = StubNeedle(
            {
                "did you get coffee": {
                    "confidence": 0.14,
                    "function_calls": [{"name": "greet_visitor", "arguments": {}}],
                },
                "I think the meeting is at 3": {
                    "confidence": 0.65,
                    "function_calls": [{"name": "ignore_unrelated", "arguments": {}}],
                },
                "Yes.": {
                    "confidence": 0.21,
                    "function_calls": [{"name": "start_conversation", "arguments": {}}],
                },
                "Yes please": {
                    "confidence": 0.72,
                    "function_calls": [{"name": "start_conversation", "arguments": {}}],
                },
                "What is the EU AI Act?": {
                    "confidence": 0.68,
                    "function_calls": [{"name": "start_conversation", "arguments": {}}],
                },
            }
        )
        agent = KioskDecisionAgent(
            language="en",
            confidence_threshold=0.38,
            transcribe_fn=lambda _audio, language=None: {"text": '"What is the EU AI Act?"'},
            needle_agent=needle,
        )

        self.assertIsNone(agent.decide_from_transcript("did you get coffee"))
        self.assertIsNone(agent.decide_from_transcript("I think the meeting is at 3"))

        short_yes = agent.decide_from_transcript("Yes.")
        self.assertIsNotNone(short_yes)
        self.assertEqual(short_yes.tool, "start_conversation")
        self.assertEqual(short_yes.initial_utterance, "")

        yes_dec = agent.decide_from_transcript("Yes please")
        self.assertEqual(yes_dec.tool, "start_conversation")
        self.assertEqual(yes_dec.initial_utterance, "")

        q_dec = agent.decide_from_audio(np.zeros(1600, dtype=np.float32))
        self.assertEqual(q_dec.tool, "start_conversation")
        self.assertEqual(q_dec.initial_utterance, "What is the EU AI Act?")

        # Direct intent guardrails catch phrasing that tiny models misroute
        for phrase in (
            "Who are you?",
            "Who are you again?",
            "Sorry, who are you again?",
            "Who's are you?",
            "What is your name again?",
            "Tell me about yourself.",
        ):
            dec = agent.decide_from_transcript(phrase)
            self.assertEqual(dec.tool, "introduce_pepper", phrase)
            self.assertEqual(dec.initial_utterance, "", phrase)

        self.assertEqual(
            agent.decide_from_transcript("Good afternoon, Pepper.").tool,
            "greet_visitor",
        )
        for decline in (
            "No, thank you.",
            "No thanks.",
            "No.",
            "Nope, I'm good.",
            "No thanks. I'm just looking around.",
            "Maybe next time, thanks.",
        ):
            self.assertEqual(
                agent.decide_from_transcript(decline).tool,
                "decline_and_goodbye",
                decline,
            )

    def test_play_animated_audio_runs_animation_and_pcm_concurrently(self):
        coordinator = ActivityCoordinator()
        events = []

        class FakeMotion:
            def wakeUp(self):
                events.append("wakeUp")

        class FakeAwareness:
            def start_looking_at_user(self):
                events.append("awareness")

        class FakeAudio:
            def sendRemoteBufferToOutput(self, frames, data):
                events.append(("pcm", frames))

        class FakeAnimPlayer:
            def run(self, path):
                events.append(("anim", path))

        speech = SpeechCapability(
            motion=FakeMotion(),
            posture=None,
            tts=None,
            animated_speech=None,
            speaking_movement=None,
            awareness=FakeAwareness(),
            audio=FakeAudio(),
            coordinator=coordinator,
        )
        anim_cap = AnimationCapability(FakeAnimPlayer(), coordinator)
        path, idx = anim_cap.resolve_variant("kiosk_greet")
        pcm = b"\x00\x00\x00\x00" * 480  # 10ms @ 48kHz stereo

        speech.play_animated_audio(
            FakeAnimPlayer(),
            path,
            pcm,
            wait_for_completion=True,
            on_animation_complete=lambda: anim_cap.mark_variant_completed("kiosk_greet", idx),
        )

        self.assertIsNone(coordinator.active_name())
        self.assertIn(("anim", path), events)
        self.assertIn(("pcm", 480), events)
        # Variant index advanced for next call
        next_path, next_idx = anim_cap.resolve_variant("kiosk_greet")
        self.assertEqual(next_idx, 1)
        self.assertNotEqual(next_path, path)


if __name__ == "__main__":
    unittest.main()
