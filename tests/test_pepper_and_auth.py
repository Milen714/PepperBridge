# Python 2.7 and Python 3 compatible tests for PepperServices, Speech, LEDs, and bridge auth.
import socket
import sys
import threading
import time
import types
import unittest

from bridge.pepper_connection import PepperConnection
from bridge.protocol import decode_json, recv_frame, send_frame
from bridge.server import PepperBridge
from pepper.activity import ActivityCoordinator
from pepper.capabilities.ear_led_animator import EarLedAnimator
from pepper.capabilities.presence import PresenceCapability
from pepper.capabilities.speech import SpeechCapability
from pepper.services import PepperServices


def _wait_until(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while not predicate():
        if time.time() >= deadline:
            raise AssertionError("Condition was not reached")
        time.sleep(0.01)


class _FakeFuture(object):
    def __init__(self, result=None):
        self._result = result

    def value(self, timeout_ms=None):
        return self._result

    def cancel(self):
        pass


class _FakeSignal(object):
    def connect(self, callback):
        self.callback = callback


class _FakeQiSession(object):
    requested_services = []

    def __init__(self):
        self.disconnected = _FakeSignal()
        self.closed = False

    def connect(self, url, _async=False):
        return _FakeFuture(None)

    def service(self, name, _async=False):
        self.requested_services.append(name)
        return _FakeFuture(object())

    def close(self, _async=False):
        self.closed = True
        return _FakeFuture(None)


class PepperServicesTests(unittest.TestCase):
    def test_leds_disabled_still_connects_audio_and_skips_tablet(self):
        fake_qi = types.ModuleType("qi")
        _FakeQiSession.requested_services = []
        fake_qi.Session = _FakeQiSession
        previous_qi = sys.modules.get("qi")
        sys.modules["qi"] = fake_qi
        try:
            services = PepperServices("127.0.0.1", leds_enabled=False)
            try:
                self.assertIsNotNone(services.get("audio"))
                self.assertIsNone(services.get("leds"))
                self.assertIn("ALAudioDevice", _FakeQiSession.requested_services)
                self.assertNotIn("ALLeds", _FakeQiSession.requested_services)
                self.assertNotIn("ALTabletService", _FakeQiSession.requested_services)
            finally:
                services.close()
        finally:
            if previous_qi is None:
                sys.modules.pop("qi", None)
            else:
                sys.modules["qi"] = previous_qi

    def test_presence_capability_rejects_esp32(self):
        self.assertEqual(PresenceCapability.validate_source("ld2410"), "ld2410")
        self.assertEqual(PresenceCapability.validate_source("pepper"), "pepper")
        with self.assertRaises(ValueError):
            PresenceCapability.validate_source("esp32")


class SpeechCapabilityTests(unittest.TestCase):
    def _make_speech(self, audio=None, behavior_manager=None, leds=None):
        events = []

        class FakeMotion(object):
            def wakeUp(self):
                events.append("wakeUp")

        class FakePosture(object):
            def goToPosture(self, name, speed):
                events.append(("posture", name))

        class FakeTTS(object):
            def setVolume(self, vol):
                events.append(("volume", vol))

        class FakeAnimatedSpeech(object):
            def setBodyLanguageMode(self, mode):
                events.append(("body_mode", mode))

            def pCall(self, method, text):
                events.append(("say", text))
                return 42

            def isRunning(self, task_id):
                return False

            def wait(self, task_id, timeout):
                return False

            def stop(self, task_id):
                events.append(("stop_task", task_id))

        class FakeSpeakingMovement(object):
            def setEnabled(self, enabled):
                events.append(("speaking_movement", enabled))

        class FakeAwareness(object):
            def start_looking_at_user(self):
                events.append("start_awareness")

            def stop_looking_at_user(self):
                events.append("stop_awareness")

        coordinator = ActivityCoordinator()
        speech = SpeechCapability(
            motion=FakeMotion(),
            posture=FakePosture(),
            tts=FakeTTS(),
            animated_speech=FakeAnimatedSpeech(),
            speaking_movement=FakeSpeakingMovement(),
            awareness=FakeAwareness(),
            audio=audio,
            coordinator=coordinator,
            behavior_manager=behavior_manager,
            leds=leds,
        )
        return speech, coordinator, events

    def test_speak_sets_volume_by_buffer_and_resets_leds(self):
        led_states = []

        class FakeLeds(object):
            def set_state(self, state):
                led_states.append(state)

        speech, coordinator, events = self._make_speech(audio=None, leds=FakeLeds())
        speech.speak("Hello Pepper", audio_buffer=None, wait_for_completion=True)
        self.assertIn(("volume", 1.0), events)
        self.assertIn(("say", b"Hello Pepper"), events)
        self.assertEqual(led_states, ["idle"])
        self.assertIsNone(coordinator.active_name())

        # Audio buffer without ALAudioDevice fails fast before waking Pepper
        events[:] = []
        with self.assertRaises(RuntimeError):
            speech.speak("Hello", audio_buffer=b"\x00" * 16, wait_for_completion=True)
        self.assertEqual(events, [])

        pcm_calls = []

        class FakeAudio(object):
            def sendRemoteBufferToOutput(self, frames, data):
                pcm_calls.append((frames, data))

        speech2, _, events2 = self._make_speech(audio=FakeAudio(), leds=FakeLeds())
        speech2.speak("With PCM", audio_buffer=b"\x00" * 16, wait_for_completion=True)
        self.assertIn(("volume", 0.0), events2)
        self.assertEqual(pcm_calls, [(4, b"\x00" * 16)])

    def test_play_animated_audio_guards_missing_audio_and_cleans_up_on_error(self):
        speech_no_audio, _, _ = self._make_speech(audio=None)
        with self.assertRaises(RuntimeError):
            speech_no_audio.play_animated_audio(None, "anim/1", b"\x00" * 16)

        anim_started = threading.Event()
        anim_stopped = threading.Event()
        completed_callback = []
        stopped_behaviors = []

        class BlockingAnimPlayer(object):
            def run(self, path):
                anim_started.set()
                anim_stopped.wait(3.0)

        class FakeBehaviorManager(object):
            def stopBehavior(self, path):
                stopped_behaviors.append(path)
                anim_stopped.set()

        class FailingAudio(object):
            def sendRemoteBufferToOutput(self, frames, data):
                anim_started.wait(1.0)
                raise RuntimeError("Speaker write failed")

        speech, coordinator, events = self._make_speech(
            audio=FailingAudio(), behavior_manager=FakeBehaviorManager()
        )
        with self.assertRaises(RuntimeError):
            speech.play_animated_audio(
                BlockingAnimPlayer(),
                "animations/Stand/Gestures/Hey_1",
                b"\x00" * 16,
                wait_for_completion=True,
                on_animation_complete=lambda: completed_callback.append(True),
            )
        self.assertEqual(stopped_behaviors, ["animations/Stand/Gestures/Hey_1"])
        self.assertIn("stop_awareness", events)
        self.assertEqual(completed_callback, [])
        self.assertIsNone(coordinator.active_name())

    def test_speech_close_cancels_running_animation(self):
        anim_started = threading.Event()
        anim_stopped = threading.Event()
        stopped_behaviors = []

        class BlockingAnimPlayer(object):
            def run(self, path):
                anim_started.set()
                anim_stopped.wait(3.0)

        class FakeBehaviorManager(object):
            def stopBehavior(self, path):
                stopped_behaviors.append(path)
                anim_stopped.set()

        class OkAudio(object):
            def sendRemoteBufferToOutput(self, frames, data):
                pass

        speech, coordinator, _ = self._make_speech(
            audio=OkAudio(), behavior_manager=FakeBehaviorManager()
        )
        speech.play_animated_audio(
            BlockingAnimPlayer(),
            "animations/Stand/Gestures/Hey_1",
            b"\x00" * 16,
            wait_for_completion=False,
        )
        self.assertTrue(anim_started.wait(1.0))
        speech.close(connected=True)
        self.assertEqual(stopped_behaviors, ["animations/Stand/Gestures/Hey_1"])
        self.assertIsNone(coordinator.active_name())


class EarLedAnimatorTests(unittest.TestCase):
    def test_idle_waits_without_polling_and_wakes_on_state_change(self):
        calls = []
        speaking_seen = threading.Event()

        class FakeLeds(object):
            def createGroup(self, name, names):
                pass

            def setIntensity(self, name, value):
                calls.append((name, value))
                if name == "LeftEarLedsEven":
                    speaking_seen.set()

            def off(self, name):
                calls.append(("off", name))

        animator = EarLedAnimator(FakeLeds())
        try:
            _wait_until(lambda: ("EarLeds", 0.15) in calls)
            before = len(calls)
            time.sleep(0.25)
            # Idle must not spin or issue extra RPCs
            self.assertEqual(len(calls), before)
            animator.set_state("speaking")
            self.assertTrue(speaking_seen.wait(1.0))
        finally:
            animator.close(connected=True)


class BridgeAuthAndLedsTests(unittest.TestCase):
    def setUp(self):
        self.bridge = None
        self.server_thread = None

    def tearDown(self):
        if self.bridge is not None:
            self.bridge.close()
        if self.server_thread is not None:
            self.server_thread.join(3.0)
            self.assertFalse(self.server_thread.is_alive())

    def _start_bridge(self, auth_token="", controller=None):
        self.bridge = PepperBridge(
            "127.0.0.1", host="127.0.0.1", port=0, auth_token=auth_token
        )
        if controller is not None:
            self.bridge.connection = PepperConnection(
                lambda on_connection_lost: controller
            )
            self.bridge.connection.HEALTH_INTERVAL = 5.0
        else:
            self.bridge.connection = PepperConnection(
                lambda on_connection_lost: (_ for _ in ()).throw(RuntimeError("offline"))
            )
            self.bridge.connection.RETRY_INTERVAL = 5.0

        self.server_thread = threading.Thread(target=self.bridge.start)
        self.server_thread.daemon = True
        self.server_thread.start()
        _wait_until(
            lambda: self.bridge.server is not None and self.bridge.server.getsockname()[1] != 0
        )
        return self.bridge.server.getsockname()

    def test_bridge_token_auth_rejects_bad_client_and_accepts_valid_client(self):
        addr = self._start_bridge(auth_token="super-secret-token")

        # 1. Wrong token is rejected and socket closed
        bad = socket.create_connection(addr, 1.0)
        try:
            bad.settimeout(2.0)
            send_frame(bad, b"J", {"command": "auth", "token": "wrong"})
            kind, payload = recv_frame(bad)
            self.assertEqual(kind, b"J")
            self.assertEqual(decode_json(payload)["status"], "error")
            with self.assertRaises((EOFError, socket.error, OSError)):
                recv_frame(bad)
        finally:
            bad.close()

        # 2. Missing auth (direct health command) is rejected
        unauth = socket.create_connection(addr, 1.0)
        try:
            unauth.settimeout(2.0)
            send_frame(unauth, b"J", {"command": "health"})
            kind, payload = recv_frame(unauth)
            self.assertEqual(kind, b"J")
            self.assertEqual(decode_json(payload)["status"], "error")
            with self.assertRaises((EOFError, socket.error, OSError)):
                recv_frame(unauth)
        finally:
            unauth.close()

        # 3. Valid token receives ok and can run commands
        good = socket.create_connection(addr, 1.0)
        try:
            good.settimeout(2.0)
            send_frame(good, b"J", {"command": "auth", "token": "super-secret-token"})
            kind, payload = recv_frame(good)
            self.assertEqual(kind, b"J")
            self.assertEqual(decode_json(payload), {"status": "ok"})

            send_frame(good, b"J", {"command": "health"})
            kind, payload = recv_frame(good)
            self.assertEqual(kind, b"J")
            self.assertTrue(decode_json(payload)["bridge_ok"])
        finally:
            good.close()

    def test_stream_audio_toggles_speaking_and_idle_leds(self):
        led_states = []

        class FakeController(object):
            def __init__(self):
                self.activities = ActivityCoordinator()

            def check_connection(self):
                pass

            def set_led_state(self, state):
                led_states.append(state)

            def speak(self, text, audio_buffer=None, wait_for_completion=False):
                time.sleep(0.05)

            def close(self):
                pass

            def abort_connection(self):
                self.activities.close()

        addr = self._start_bridge(auth_token="", controller=FakeController())
        _wait_until(lambda: self.bridge.pepper_active)

        client = socket.create_connection(addr, 1.0)
        try:
            client.settimeout(2.0)
            send_frame(
                client,
                b"J",
                {
                    "command": "stream_audio",
                    "text": "Hi",
                    "sample_rate": 48000,
                    "channels": 2,
                    "format": "s16le",
                },
            )
            _, payload = recv_frame(client)
            self.assertEqual(decode_json(payload)["status"], "ready_for_audio")
            send_frame(client, b"P", b"\x00" * 16)
            send_frame(client, b"F", b"")
            _, payload = recv_frame(client)
            self.assertEqual(decode_json(payload)["status"], "playback_complete")
            _wait_until(lambda: led_states and led_states[-1] == "idle")
            self.assertIn("speaking", led_states)
            self.assertEqual(led_states[-1], "idle")
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
