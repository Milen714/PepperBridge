import asyncio
import importlib.util
import json
import os
import socket
import sys
import threading
import time
import types
import unittest
from unittest import mock

import numpy as np

from bridge.protocol import decode_json, recv_frame, send_frame
from bridge.server import PepperBridge
from pepper.activity import ActivityCoordinator
from pepper.capabilities.animation import AnimationCapability
from pepper.capabilities.speech import SpeechCapability
from pi_kiosk.main import PiKioskRunner
from pi_kiosk.transcriber import WhistleTranscriber, clean_transcript
from pi_kiosk.vad import FRAME_BYTES, FRAME_SAMPLES, SpeechSegmenter
from pi_kiosk.zone_tracker import ZoneTracker


def _load_pi_audio_modules():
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

    pi_audio_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "pi_audio")
    )
    ps_path = os.path.join(pi_audio_dir, "presence_sensor.py")
    ps_spec = importlib.util.spec_from_file_location("presence_sensor", ps_path)
    ps_mod = importlib.util.module_from_spec(ps_spec)
    sys.modules["presence_sensor"] = ps_mod
    ps_spec.loader.exec_module(ps_mod)

    srv_path = os.path.join(pi_audio_dir, "server.py")
    srv_spec = importlib.util.spec_from_file_location("pi_audio_server", srv_path)
    srv_mod = importlib.util.module_from_spec(srv_spec)
    srv_spec.loader.exec_module(srv_mod)
    return ps_mod, srv_mod, FakeTargetStatus


def _load_presence_sensor_class():
    ps_mod, _, FakeTargetStatus = _load_pi_audio_modules()
    return ps_mod.PresenceSensor, FakeTargetStatus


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
            trigger_retry_sec=3.0,
        )
        # Enter far at t=0 -> no immediate trigger
        self.assertIsNone(
            tracker.update({"available": True, "zone": "far", "distance_cm": 190}, now=0.0)
        )
        # Still dwelling at t=1.6 -> greets passerby, but stage waits for backend confirmation
        trig1 = tracker.update(
            {"available": True, "zone": "far", "distance_cm": 185}, now=1.6
        )
        self.assertIsNotNone(trig1)
        self.assertEqual(trig1.tool, "greet_visitor")
        self.assertEqual(tracker.stage, "idle")
        # Local retry cooldown prevents spamming before backend confirms
        self.assertIsNone(
            tracker.update({"available": True, "zone": "far", "distance_cm": 185}, now=2.0)
        )
        # If backend never confirmed, retries after trigger_retry_sec
        retry = tracker.update(
            {"available": True, "zone": "far", "distance_cm": 185}, now=4.7
        )
        self.assertIsNotNone(retry)
        self.assertEqual(retry.tool, "greet_visitor")
        # Backend confirms action_applied -> stage advances to greeted and starts 10s cooldown
        tracker.record_action("greet_visitor", now=4.8)
        self.assertEqual(tracker.stage, "greeted")

        # Move to near at t=5.0 (within 10s cooldown), jitter near<->close without resetting dwell
        self.assertIsNone(
            tracker.update({"available": True, "zone": "near", "distance_cm": 115}, now=5.0)
        )
        self.assertIsNone(
            tracker.update({"available": True, "zone": "close", "distance_cm": 75}, now=8.0)
        )
        self.assertIsNone(
            tracker.update({"available": True, "zone": "near", "distance_cm": 85}, now=14.0)
        )
        # At t=15.0 (cooldown passed and combined near/close dwell >= 2s) -> introduce_pepper
        trig2 = tracker.update(
            {"available": True, "zone": "close", "distance_cm": 78}, now=15.0
        )
        self.assertIsNotNone(trig2)
        self.assertEqual(trig2.tool, "introduce_pepper")
        tracker.record_action("introduce_pepper", now=15.1)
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

    def test_zone_tracker_near_close_jitter_and_unavailable_reset(self):
        tracker = ZoneTracker(near_dwell_sec=2.0, absent_reset_sec=5.0)
        self.assertIsNone(
            tracker.update({"available": True, "zone": "near", "distance_cm": 82}, now=10.0)
        )
        self.assertIsNone(
            tracker.update({"available": True, "zone": "close", "distance_cm": 78}, now=11.0)
        )
        self.assertIsNone(
            tracker.update({"available": True, "zone": "near", "distance_cm": 81}, now=11.8)
        )
        trig = tracker.update({"available": True, "zone": "close", "distance_cm": 79}, now=12.1)
        self.assertIsNotNone(trig)
        self.assertEqual(trig.tool, "introduce_pepper")
        tracker.record_action("introduce_pepper", now=12.1)
        self.assertEqual(tracker.stage, "invited")

        # Radar disconnects -> stage resets after absent_reset_sec
        self.assertIsNone(tracker.update({"available": False}, now=20.0))
        self.assertEqual(tracker.stage, "invited")
        self.assertIsNone(tracker.update({"available": False}, now=25.1))
        self.assertEqual(tracker.stage, "idle")

    def test_presence_sensor_starts_absent_at_t0_and_reconnects_on_stall(self):
        ps_mod, _, _ = _load_pi_audio_modules()
        sensor = ps_mod.PresenceSensor(read_timeout_sec=0.05, reconnect_delay_sec=0.02)
        with mock.patch.object(ps_mod.time, "monotonic", return_value=0.0):
            snap = sensor.snapshot()
        self.assertFalse(snap["present"])
        self.assertFalse(snap["available"])
        self.assertEqual(snap["zone"], "absent")

        connect_count = 0
        reconnected = threading.Event()

        class StallingLD2410:
            def __init__(self, port, baud_rate=9600):
                pass

            async def __aenter__(self):
                nonlocal connect_count
                connect_count += 1
                if connect_count >= 2:
                    reconnected.set()
                return self

            async def __aexit__(self, *args):
                return False

            async def get_reports(self):
                await asyncio.sleep(10.0)
                if False:
                    yield None

        with mock.patch.object(ps_mod, "LD2410", StallingLD2410):
            sensor.start()
            try:
                self.assertTrue(reconnected.wait(timeout=2.0))
            finally:
                t0 = time.monotonic()
                sensor.stop()
                self.assertLess(time.monotonic() - t0, 1.0)
                self.assertFalse(sensor._thread.is_alive())

    def test_capture_coordinator_preempts_standby_and_caches_device(self):
        _, srv_mod, _ = _load_pi_audio_modules()
        coord = srv_mod.CaptureCoordinator()

        class FakeConn:
            def __init__(self):
                self.shutdown_called = False

            def shutdown(self, how):
                self.shutdown_called = True

        class FakeProc:
            def __init__(self):
                self.terminated = False

            def terminate(self):
                self.terminated = True

        conn = FakeConn()
        proc = FakeProc()
        stop_event = coord.try_acquire_standby(conn)
        self.assertIsNotNone(stop_event)
        coord.register_standby_proc(proc)
        # Second standby rejected while first holds lock
        self.assertIsNone(coord.try_acquire_standby(FakeConn()))

        acquired = threading.Event()

        def take_priority():
            coord.acquire_priority()
            acquired.set()

        t = threading.Thread(target=take_priority, daemon=True)
        t.start()
        self.assertTrue(stop_event.wait(1.0))
        self.assertTrue(proc.terminated)
        self.assertTrue(conn.shutdown_called)
        self.assertFalse(acquired.is_set())
        coord.release_standby()
        self.assertTrue(acquired.wait(1.0))
        # Standby rejected while priority holds lock
        self.assertIsNone(coord.try_acquire_standby(FakeConn()))
        coord.release_priority()
        self.assertIsNotNone(coord.try_acquire_standby(FakeConn()))
        coord.release_standby()

        # Device caching & invalidation
        srv_mod.invalidate_device()
        with mock.patch.object(srv_mod, "detect_device", side_effect=["plughw:1,0", "plughw:2,0"]) as m:
            self.assertEqual(srv_mod.get_device(), "plughw:1,0")
            self.assertEqual(srv_mod.get_device(), "plughw:1,0")
            self.assertEqual(m.call_count, 1)
            srv_mod.invalidate_device()
            self.assertEqual(srv_mod.get_device(), "plughw:2,0")
            self.assertEqual(m.call_count, 2)

    def test_pi_kiosk_runner_mode_mute_drain_and_keepalive(self):
        ps_mod, srv_mod, _ = _load_pi_audio_modules()

        class CountingSegmenter:
            def __init__(self):
                self.reset_count = 0
                self.fed_frames = []

            def reset(self):
                self.reset_count += 1

            def feed_pcm16(self, frame):
                self.fed_frames.append(frame)
                if len(self.fed_frames) == 1:
                    return np.zeros(FRAME_SAMPLES, dtype=np.float32)
                return None

        transcribe_started = threading.Event()
        release_transcribe = threading.Event()

        class SlowTranscriber:
            def transcribe(self, audio):
                transcribe_started.set()
                release_transcribe.wait(2.0)
                return "Hello Pepper"

        sent_messages = []

        class FakeWs:
            async def send(self, raw):
                sent_messages.append(json.loads(raw))

        seg = CountingSegmenter()
        runner = PiKioskRunner(
            zone_tracker=ZoneTracker(),
            segmenter=seg,
            transcriber=SlowTranscriber(),
        )
        runner._ws = FakeWs()

        async def run_scenario():
            # Mode & playback_state message handling
            await runner._handle_backend_message(json.dumps({"type": "set_mode", "mode": "standby"}))
            self.assertEqual(runner.mode, "standby")
            await runner._handle_backend_message(json.dumps({"type": "playback_state", "speaking": True}))
            self.assertTrue(runner.pepper_speaking)
            await runner._handle_backend_message(json.dumps({"type": "playback_state", "speaking": False}))
            self.assertFalse(runner.pepper_speaking)
            self.assertGreater(runner.mute_until, time.monotonic())
            await runner._handle_backend_message(json.dumps({"type": "action_applied", "tool": "greet_visitor"}))
            self.assertEqual(runner.zone_tracker.stage, "greeted")

            # Start a tiny TCP server feeding frames to verify continuous draining
            frames_written = 0

            async def handle_audio(reader, writer):
                nonlocal frames_written
                try:
                    # 1st frame triggers utterance; next 5 frames arrive during slow transcription
                    for idx in range(6):
                        writer.write(bytes([idx + 1]) * FRAME_BYTES)
                        await writer.drain()
                        frames_written += 1
                        if idx == 0:
                            await asyncio.to_thread(transcribe_started.wait, 2.0)
                        await asyncio.sleep(0.01)
                    # Wait briefly while absent to verify reset() is not spammed per frame
                    runner.zone_tracker.zone = "absent"
                    for _ in range(4):
                        writer.write(b"\x00" * FRAME_BYTES)
                        await writer.drain()
                        await asyncio.sleep(0.01)
                    release_transcribe.set()
                    await asyncio.sleep(0.05)
                finally:
                    runner.request_stop()
                    writer.close()

            server = await asyncio.start_server(handle_audio, "127.0.0.1", 0)
            runner.audio_host = "127.0.0.1"
            runner.standby_audio_port = server.sockets[0].getsockname()[1]
            runner.mute_until = 0.0
            runner.zone_tracker.zone = "near"
            seg.reset_count = 0

            async with server:
                await runner._audio_loop()

            # All 6 frames were drained while transcribing, and ONLY frame 1 reached VAD
            self.assertEqual(frames_written, 6)
            self.assertEqual(len(seg.fed_frames), 1)
            # reset() called once on stream connect + once in finally (NOT once per muted chunk!)
            self.assertLessEqual(seg.reset_count, 3)
            self.assertEqual(len(sent_messages), 1)
            self.assertEqual(sent_messages[0]["transcript"], "Hello Pepper")

        asyncio.run(run_scenario())

        # Persistent HTTP/1.1 keep-alive /presence polling
        sensor = ps_mod.PresenceSensor()
        srv_mod.PresenceHandler.sensor = sensor
        httpd = srv_mod.PresenceHTTPServer(("127.0.0.1", 0), srv_mod.PresenceHandler)
        self.assertTrue(httpd.daemon_threads)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            runner.audio_host = "127.0.0.1"
            runner.presence_port = httpd.server_address[1]
            s1 = runner._fetch_presence()
            conn1 = runner._presence_conn
            s2 = runner._fetch_presence()
            self.assertIs(runner._presence_conn, conn1)
            self.assertFalse(s1["available"])
            self.assertEqual(s1, s2)
        finally:
            runner._close_presence_conn()
            httpd.shutdown()
            httpd.server_close()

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

    def test_whistle_transcriber_cleans_quotes_and_ignores_fillers(self):
        self.assertEqual(clean_transcript('"Who are you again?"'), "Who are you again?")
        self.assertEqual(clean_transcript("  'No, thank you.'  "), "No, thank you.")

        outputs = iter([{"text": '"What is the EU AI Act?"'}, {"text": "..."}, {"text": "um"}])
        stt = WhistleTranscriber(
            language="en",
            transcribe_fn=lambda _audio, language=None: next(outputs),
        )
        self.assertEqual(
            stt.transcribe(np.zeros(1600, dtype=np.float32)),
            "What is the EU AI Act?",
        )
        self.assertIsNone(stt.transcribe(np.zeros(1600, dtype=np.float32)))
        self.assertIsNone(stt.transcribe(np.zeros(1600, dtype=np.float32)))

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
