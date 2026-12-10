import functools
import socket
import threading
import time
import unittest

from bridge.pepper_connection import PepperConnection
from bridge.protocol import decode_json, recv_frame, send_frame
from bridge.server import PepperBridge
from pepper.activity import ActivityCoordinator
from pepper.capabilities.animation import AnimationCapability


def wait_until(predicate):
    deadline = time.time() + 3.0
    while not predicate():
        if time.time() >= deadline:
            raise AssertionError("Condition was not reached")
        time.sleep(0.01)


class FakePiAudio(object):
    def __init__(self):
        self.end_recording = None

    def person_present(self):
        return True

    def start_microphone_recording(self, on_audio, on_end):
        self.end_recording = on_end
        on_audio(b"mic audio")

    def stop_microphone_recording(self):
        end_recording = self.end_recording
        self.end_recording = None
        if end_recording:
            end_recording(None)

    stop = stop_microphone_recording


class FakeController(object):
    def __init__(self, on_connection_lost):
        self.on_connection_lost = on_connection_lost
        self.activities = ActivityCoordinator()
        self.connected = True
        self.abort_called = threading.Event()
        self.close_called = threading.Event()
        self.playback_started = threading.Event()
        self.led_started = threading.Event()
        self.release_led = threading.Event()
        self.block_playback = False
        self.block_led = False
        self.spoken = []

    def check_connection(self):
        if not self.connected:
            raise RuntimeError("Heartbeat failed")

    def abort_connection(self):
        self.activities.close()
        self.abort_called.set()

    def close(self):
        self.close_called.set()

    def set_led_state(self, state):
        if self.block_led:
            self.led_started.set()
            self.release_led.wait(3.0)

    def is_person_present(self):
        return True

    def execute_animation(self, action):
        if action != "think":
            raise ValueError("Invalid gesture")
        if not self.connected:
            raise RuntimeError("ALAnimationPlayer::run\n module destroyed")
        return {"status": "success", "execution": "started"}

    def speak(self, text, audio_buffer=None, wait_for_completion=False):
        self.spoken.append((text, audio_buffer))
        if self.block_playback:
            self.playback_started.set()
            self.abort_called.wait(3.0)
            raise RuntimeError("Playback interrupted by lost connection")


class BridgeOutageTest(unittest.TestCase):
    def setUp(self):
        self.bridge = None
        self.client = None
        self.server_thread = None
        self.controllers = []
        self.attempts = []
        self.robot_available = threading.Event()

    def tearDown(self):
        for controller in self.controllers:
            controller.release_led.set()
        if self.client is not None:
            self.client.close()
        if self.bridge is not None:
            self.bridge.close()
        if self.server_thread is not None:
            self.server_thread.join(3.0)
            self.assertFalse(self.server_thread.is_alive())

    def connect_robot(self, on_connection_lost):
        self.attempts.append(time.time())
        if not self.robot_available.is_set():
            raise RuntimeError("Robot is powered off")
        controller = FakeController(on_connection_lost)
        self.controllers.append(controller)
        return controller

    def start_bridge(self, presence_source="ld2410", health_interval=0.05):
        self.bridge = PepperBridge(
            "127.0.0.1", host="127.0.0.1", port=0, presence_source=presence_source,
        )
        self.bridge.audio_client = FakePiAudio()
        self.bridge.connection = PepperConnection(self.connect_robot)
        self.assertEqual(self.bridge.connection.RETRY_INTERVAL, 10.0)
        self.bridge.connection.RETRY_INTERVAL = 0.1
        self.bridge.connection.HEALTH_INTERVAL = health_interval
        self.server_thread = threading.Thread(target=self.bridge.start)
        self.server_thread.daemon = True
        self.server_thread.start()

        def connect_backend():
            server = self.bridge.server
            if server is None:
                return False
            try:
                address = server.getsockname()
                if address[1] == 0:
                    return False
                self.client = socket.create_connection(address, 0.2)
            except socket.error:
                return False
            self.client.settimeout(3.0)
            return True

        wait_until(connect_backend)

    def receive(self, kind=b"J"):
        received, payload = recv_frame(self.client)
        self.assertEqual(received, kind)
        if kind in (b"J", b"E"):
            return decode_json(payload)
        return payload

    def command(self, command, **payload):
        payload["command"] = command
        send_frame(self.client, b"J", payload)
        if command != "stop_pepper_recording":
            return self.receive()

    def start_playback(self):
        return self.command(
            "stream_audio", text="Hello", sample_rate=48000, channels=2, format="s16le",
        )

    def assert_unavailable(self, response):
        self.assertEqual(response["status"], "warning")
        self.assertEqual(response["code"], "pepper_unavailable")

    def test_start_offline_and_record_then_recover_on_same_socket(self):
        self.start_bridge()
        self.assertFalse(self.bridge.pepper_active)
        self.assert_unavailable(self.command("gesture", target="think"))
        self.assert_unavailable(self.command("speak", target="Hello"))
        self.assert_unavailable(self.start_playback())
        self.assertEqual(self.command("person_present"), {"status": "success", "present": True})

        recording = self.command("start_pepper_recording")
        self.assertEqual(recording["status"], "pepper_recording_started")
        self.assertEqual(self.receive(b"A"), b"mic audio")
        self.command("stop_pepper_recording")
        self.assertEqual(self.receive(b"E"), {"event": "pepper_recording_stopped", "error": None})

        wait_until(lambda: len(self.attempts) >= 2)
        self.assertGreaterEqual(self.attempts[1] - self.attempts[0], 0.09)
        self.robot_available.set()
        wait_until(lambda: self.bridge.pepper_active)
        self.assertEqual(self.command("gesture", target="think")["status"], "success")
        self.assertEqual(self.start_playback()["status"], "ready_for_audio")
        send_frame(self.client, b"P", b"\0" * 4)
        send_frame(self.client, b"F", b"")
        self.assertEqual(self.receive()["status"], "playback_complete")
        self.assertEqual(self.controllers[0].spoken, [("Hello", b"\0" * 4)])

    def test_generation_loss_during_transfer_and_late_callback(self):
        self.robot_available.set()
        self.start_bridge(presence_source="pepper")
        wait_until(lambda: self.bridge.pepper_active)
        controller = self.controllers[0]
        self.assertEqual(self.start_playback()["status"], "ready_for_audio")
        send_frame(self.client, b"P", b"\0" * 4)
        controller.on_connection_lost("Connection dropped")
        wait_until(lambda: self.bridge.pepper_active and len(self.controllers) == 2)

        # The old transfer must not play even if Pepper is already back online.
        send_frame(self.client, b"P", b"\0" * 4)
        send_frame(self.client, b"F", b"")
        self.assert_unavailable(self.receive())
        self.assertEqual(self.controllers[1].spoken, [])
        self.assertTrue(controller.abort_called.is_set())

        controller.on_connection_lost("Late callback")
        self.assertEqual(self.command("person_present")["present"], True)

    def test_loss_during_speaker_playback_warns_and_socket_survives(self):
        self.robot_available.set()
        self.start_bridge(presence_source="pepper")
        wait_until(lambda: self.bridge.pepper_active)
        controller = self.controllers[0]
        controller.block_playback = True
        self.assertEqual(self.start_playback()["status"], "ready_for_audio")
        send_frame(self.client, b"P", b"\0" * 4)
        send_frame(self.client, b"F", b"")
        self.assertTrue(controller.playback_started.wait(3.0))
        self.robot_available.clear()
        controller.on_connection_lost("Network down")
        self.assert_unavailable(self.receive())
        self.assert_unavailable(self.command("person_present"))
        self.robot_available.set()
        wait_until(lambda: self.bridge.pepper_active)
        self.assertEqual(self.command("person_present")["present"], True)

    def test_recording_acknowledgements_do_not_wait_for_led_rpc(self):
        self.robot_available.set()
        self.start_bridge()
        wait_until(lambda: self.bridge.pepper_active)
        controller = self.controllers[0]
        controller.block_led = True
        self.assertEqual(self.command("start_pepper_recording")["status"], "pepper_recording_started")
        self.assertTrue(controller.led_started.wait(3.0))
        self.assertEqual(self.receive(b"A"), b"mic audio")
        self.command("stop_pepper_recording")
        self.assertEqual(self.receive(b"E")["event"], "pepper_recording_stopped")
        self.assertFalse(controller.release_led.is_set())

    def test_loss_wakes_playback_waiting_for_a_gesture(self):
        self.robot_available.set()
        self.start_bridge()
        wait_until(lambda: self.bridge.pepper_active)
        controller = self.controllers[0]
        controller.activities.acquire("animation")
        self.assertEqual(self.start_playback()["status"], "ready_for_audio")
        send_frame(self.client, b"P", b"\0" * 4)
        send_frame(self.client, b"F", b"")
        self.assertEqual(self.receive()["status"], "waiting_for_activity")
        controller.on_connection_lost("Network down")
        self.assert_unavailable(self.receive())
        self.assertEqual(controller.spoken, [])

    def test_ordinary_command_error_then_destroyed_module(self):
        self.robot_available.set()
        self.start_bridge(health_interval=3.0)
        wait_until(lambda: self.bridge.pepper_active)
        controller = self.controllers[0]
        self.assertEqual(self.command("gesture", target="unknown")["status"], "error")
        self.assertTrue(self.bridge.pepper_active)

        controller.connected = False
        self.assert_unavailable(self.command("gesture", target="think"))
        wait_until(lambda: self.bridge.pepper_active and len(self.controllers) == 2)

    def test_heartbeat_detects_silent_loss(self):
        self.robot_available.set()
        self.start_bridge()
        wait_until(lambda: self.bridge.pepper_active)
        controller = self.controllers[0]
        self.robot_available.clear()
        controller.connected = False
        self.assertTrue(controller.abort_called.wait(3.0))
        self.assert_unavailable(self.command("gesture", target="think"))

    def test_shutdown_interrupts_retry_wait(self):
        self.start_bridge()
        wait_until(lambda: bool(self.attempts))
        self.bridge.close()
        attempt_count = len(self.attempts)
        time.sleep(0.15)
        self.assertEqual(len(self.attempts), attempt_count)
        self.assertFalse(self.bridge.connection._worker.is_alive())

    def test_health_command_reports_bridge_and_robot_transitions(self):
        self.start_bridge()
        wait_until(lambda: bool(self.attempts))
        offline_health = self.command("health")
        self.assertEqual(offline_health["status"], "success")
        self.assertTrue(offline_health["bridge_ok"])
        self.assertFalse(offline_health["robot_available"])
        self.assertTrue(offline_health["reason"])

        self.robot_available.set()
        wait_until(lambda: self.bridge.pepper_active)
        online_health = self.command("health")
        self.assertEqual(
            online_health,
            {
                "status": "success",
                "bridge_ok": True,
                "robot_available": True,
                "reason": None,
            },
        )

        controller = self.controllers[0]
        self.robot_available.clear()
        controller.on_connection_lost("Network down")
        wait_until(lambda: not self.bridge.pepper_active)
        lost_health = self.command("health")
        self.assertEqual(lost_health["status"], "success")
        self.assertTrue(lost_health["bridge_ok"])
        self.assertFalse(lost_health["robot_available"])
        self.assertIn("Network down", lost_health["reason"])

        self.robot_available.set()
        wait_until(lambda: self.bridge.pepper_active)
        recovered_health = self.command("health")
        self.assertTrue(recovered_health["robot_available"])
        self.assertIsNone(recovered_health["reason"])

    def test_animation_execute_is_non_blocking_and_returns_busy_when_overlapping(self):
        started = threading.Event()
        release = threading.Event()

        class BlockingPlayer(object):
            def run(self, animation):
                started.set()
                release.wait(3.0)

        coordinator = ActivityCoordinator()
        capability = AnimationCapability(BlockingPlayer(), coordinator)
        try:
            first = capability.execute("think")
            self.assertEqual(first["status"], "success")
            self.assertEqual(first["execution"], "started")
            self.assertTrue(started.wait(1.0))

            second = capability.execute("explain")
            self.assertEqual(second["status"], "busy")
        finally:
            release.set()
        self.assertTrue(coordinator.wait_until_idle(2.0))
        third = capability.execute("explain")
        self.assertEqual(third["status"], "success")
        self.assertTrue(coordinator.wait_until_idle(2.0))


if __name__ == "__main__":
    unittest.main()
