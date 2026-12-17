# Python 2.7 NAOqi host. One backend socket and a Pi audio service client.
import hmac
import logging
import os
import socket
import threading
from functools import partial

from bridge.pepper_connection import PepperConnection
from bridge.protocol import decode_json, recv_frame, send_frame
from clients.pi_audio import PiAudioClient
from pepper.capabilities.presence import PresenceCapability
from pepper.controller import PepperController
from pepper.services import is_connection_error

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("PepperBridge")

try:
    _TEXT_TYPE = unicode
except NameError:
    _TEXT_TYPE = str

TYPE_JSON = b"J"
TYPE_PCM = b"P"
TYPE_FINISH = b"F"
PEPPER_UNAVAILABLE = {
    "status": "warning",
    "code": "pepper_unavailable",
    "message": "Pepper is unavailable. Try again shortly.",
}


def _to_utf8_bytes(value):
    if isinstance(value, bytes):
        return value
    return value.encode("utf-8")


def _tokens_match(provided, expected):
    if not isinstance(provided, (bytes, _TEXT_TYPE)):
        return False
    left = _to_utf8_bytes(provided)
    right = _to_utf8_bytes(expected)
    if hasattr(hmac, "compare_digest"):
        return hmac.compare_digest(left, right)
    if len(left) != len(right):
        return False
    diff = 0
    for a, b in zip(bytearray(left), bytearray(right)):
        diff |= a ^ b
    return diff == 0


def _configure_client_socket(client):
    client.setblocking(True)
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    client.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for opt_name, value in (
        ("TCP_KEEPIDLE", 15),
        ("TCP_KEEPINTVL", 5),
        ("TCP_KEEPCNT", 3),
    ):
        opt = getattr(socket, opt_name, None)
        if opt is not None:
            try:
                client.setsockopt(socket.IPPROTO_TCP, opt, value)
            except (OSError, socket.error):
                pass


class PepperBridge(object):
    ACTIVITY_WAIT_TIMEOUT = 120.0
    AUTH_TIMEOUT = 5.0
    MAX_PLAY_BYTES = 32 * 1024 * 1024

    def __init__(
        self, pepper_ip, host="0.0.0.0", port=9999,
        pepper_port=9559, presence_source="ld2410",
        audio_host="pi-audio", audio_port=50005, presence_port=50006,
        auth_token=None
    ):
        if presence_source is None:
            presence_source = os.environ.get("PRESENCE_SOURCE", "ld2410")
        if auth_token is None:
            auth_token = os.environ.get("PEPPER_BRIDGE_TOKEN", "")
        self.auth_token = (auth_token or "").strip()
        self.presence_source = PresenceCapability.validate_source(presence_source)
        self.audio_client = PiAudioClient(
            audio_host, audio_port, presence_port=presence_port
        )
        self.connection = PepperConnection(partial(
            PepperController, pepper_ip, int(pepper_port),
            presence_source=self.presence_source, radar_client=self.audio_client,
        ))
        self.host, self.port = host, int(port)
        self.server = None
        self.client = None
        self.write_lock = threading.Lock()
        self.play_buffer = None
        self.play_text = ""
        self.play_animation = None
        self.play_controller = None

        self._closed = False
        self._close_lock = threading.Lock()
        self._led_updates = threading.Condition()
        self._pending_led = None
        self._led_worker = None

    @property
    def pepper_active(self):
        return self.connection.controller is not None

    def send(self, kind, payload, expected_client=None):
        with self.write_lock:
            client = self.client
            if client is None:
                return
            if expected_client is not None and client is not expected_client:
                return
            send_frame(client, kind, payload)

    def _queue_led(self, state, client, pepper=None):
        with self._led_updates:
            if self._closed or self.client is not client:
                return
            if pepper is None:
                pepper = self.connection.controller
            self._pending_led = (pepper, state)
            self._led_updates.notify()

    def _update_recording_leds(self):
        while True:
            with self._led_updates:
                while self._pending_led is None and not self._closed:
                    self._led_updates.wait()
                if self._closed:
                    return
                pepper, state = self._pending_led
                self._pending_led = None
            if pepper is not None and self.connection.controller is pepper:
                try:
                    pepper.set_led_state(state)
                except Exception as exc:
                    if is_connection_error(exc):
                        self.connection.invalidate(pepper, str(exc))
                    else:
                        log.exception("Could not set Pepper LEDs")

    def on_microphone_audio(self, client, data):
        try:
            self.send(b"A", data, expected_client=client)
        except Exception:
            log.exception("Cannot forward microphone frame")
            if self.client is client:
                self.audio_client.stop_microphone_recording()

    def on_microphone_end(self, client, error):
        self._queue_led("idle", client)
        try:
            self.send(
                b"E",
                {"event": "pepper_recording_stopped", "error": error},
                expected_client=client,
            )
        except Exception:
            log.exception("Cannot deliver microphone completion")

    def _robot_reply(self, pepper, result):
        if self.connection.controller is not pepper:
            result = PEPPER_UNAVAILABLE
        self.send(TYPE_JSON, result)

    def _robot_error(self, pepper, operation, exc):
        if is_connection_error(exc):
            self.connection.invalidate(pepper, str(exc))
        if self.connection.controller is pepper:
            log.exception("%s failed", operation)
        self._robot_reply(pepper, {"status": "error", "message": str(exc)})

    def _clear_playback(self):
        self.play_buffer = None
        self.play_text = ""
        self.play_animation = None
        self.play_controller = None

    def command(self, msg):
        command = msg.get("command")
        if command == "auth":
            if not self.auth_token or _tokens_match(msg.get("token"), self.auth_token):
                self.send(TYPE_JSON, {"status": "ok"})
            else:
                self.send(TYPE_JSON, {"status": "error", "message": "Unauthorized"})
            return
        if command == "health":
            robot_available, reason = self.connection.health_status()
            self.send(
                TYPE_JSON,
                {
                    "status": "success",
                    "bridge_ok": True,
                    "robot_available": robot_available,
                    "reason": reason,
                },
            )
            return
        if command == "start_pepper_recording":
            log.info("Starting Pepper microphone recording")
            client = self.client
            # Reply before audio starts, so the backend knows what follows.
            self.send(
                TYPE_JSON,
                {
                    "status": "pepper_recording_started",
                    "sample_rate": 16000,
                    "channels": 1,
                    "format": "s16le",
                },
            )
            self._queue_led("listening", client)
            try:
                self.audio_client.start_microphone_recording(
                    partial(self.on_microphone_audio, client),
                    partial(self.on_microphone_end, client),
                )
            except Exception as exc:
                self.on_microphone_end(client, str(exc))
            return
        if command == "stop_pepper_recording":
            log.info("Stopping Pepper microphone recording")
            self.audio_client.stop_microphone_recording()
            return
        if command == "person_present" and self.presence_source != "pepper":
            try:
                present = self.audio_client.person_present()
            except Exception as exc:
                log.exception("Pi presence detection failed")
                self.send(TYPE_JSON, {"status": "error", "message": str(exc)})
            else:
                self.send(TYPE_JSON, {"status": "success", "present": present})
            return
        if command not in ("stream_audio", "speak", "gesture", "person_present"):
            self.send(TYPE_JSON, {"status": "error", "message": "Unknown command"})
            return

        pepper = self.connection.controller
        if pepper is None:
            self.send(TYPE_JSON, PEPPER_UNAVAILABLE)
            return
        if command == "stream_audio":
            if self.play_buffer is not None:
                self.send(
                    TYPE_JSON, {"status": "error", "message": "Playback already active"}
                )
                return
            if (
                msg.get("sample_rate") != 48000
                or msg.get("channels") != 2
                or msg.get("format") != "s16le"
            ):
                self.send(
                    TYPE_JSON,
                    {"status": "error", "message": "Expected 48000 Hz stereo s16le"},
                )
                return
            animation = msg.get("animation")
            if animation is not None and not isinstance(animation, (bytes, _TEXT_TYPE)):
                self.send(
                    TYPE_JSON,
                    {"status": "error", "message": "Invalid animation name"},
                )
                return
            self.play_buffer = bytearray()
            self.play_text = msg.get("text", "")
            self.play_animation = animation
            self.play_controller = pepper
            self.send(TYPE_JSON, {"status": "ready_for_audio"})
            return

        try:
            if command == "person_present":
                result = {"status": "success", "present": pepper.is_person_present()}
            else:
                if self.play_buffer is not None:
                    raise RuntimeError("Cannot %s while audio is buffered" % command)
                if command == "speak":
                    self._queue_led("speaking", self.client, pepper)
                    try:
                        pepper.speak(msg.get("target", ""))
                    except Exception:
                        self._queue_led("idle", self.client, pepper)
                        raise
                    result = {"status": "success"}
                else:
                    log.info("Executing gesture: %s", msg.get("target"))
                    result = pepper.execute_animation(msg.get("target"))
        except Exception as exc:
            self._robot_error(pepper, command, exc)
        else:
            self._robot_reply(pepper, result)

    def _finish_playback(self):
        if self.play_buffer is None:
            raise ValueError("Unexpected playback finish")
        pepper = self.play_controller
        samples = bytes(self.play_buffer)
        text = self.play_text
        animation = self.play_animation
        self._clear_playback()
        if self.connection.controller is not pepper:
            self.send(TYPE_JSON, PEPPER_UNAVAILABLE)
            return
        active_activity = pepper.activities.active_name()
        if active_activity is not None:
            log.info("Waiting for Pepper activity %s before audio playback", active_activity)
            self.send(
                TYPE_JSON,
                {"status": "waiting_for_activity", "activity": active_activity},
            )
            idle = pepper.activities.wait_until_idle(self.ACTIVITY_WAIT_TIMEOUT)
            if self.connection.controller is not pepper:
                self.send(TYPE_JSON, PEPPER_UNAVAILABLE)
                return
            if not idle:
                self.send(
                    TYPE_JSON,
                    {"status": "error", "message": "Timed out waiting for Pepper activity to finish"},
                )
                return
        self._queue_led("speaking", self.client, pepper)
        try:
            if animation:
                pepper.play_animated_audio(
                    animation, audio_buffer=samples, wait_for_completion=True
                )
            else:
                pepper.speak(text, audio_buffer=samples, wait_for_completion=True)
        except Exception as exc:
            self._robot_error(pepper, "Speaker playback", exc)
        else:
            self._robot_reply(
                pepper,
                {"status": "playback_complete", "message": "Audio playback completed"},
            )
        finally:
            self._queue_led("idle", self.client, pepper)

    def _authenticate_client(self, client):
        client.settimeout(self.AUTH_TIMEOUT)
        try:
            kind, payload = recv_frame(client)
            msg = decode_json(payload) if kind == TYPE_JSON else None
        except (socket.error, OSError, EOFError):
            log.warning("Backend disconnected during authentication")
            return False
        except Exception:
            log.warning("Invalid authentication frame from backend")
            msg = None
        finally:
            try:
                client.settimeout(None)
            except (socket.error, OSError):
                pass
        if (
            isinstance(msg, dict)
            and msg.get("command") == "auth"
            and _tokens_match(msg.get("token"), self.auth_token)
        ):
            self.send(TYPE_JSON, {"status": "ok"}, expected_client=client)
            return True
        log.warning("Rejected unauthenticated backend connection")
        try:
            self.send(
                TYPE_JSON,
                {"status": "error", "message": "Unauthorized"},
                expected_client=client,
            )
        except (socket.error, OSError):
            pass
        return False

    def serve_client(self, client):
        with self._close_lock:
            if self._closed:
                return
            self.client = client
        try:
            if self.auth_token and not self._authenticate_client(client):
                return
            while True:
                kind, payload = recv_frame(client)
                if kind == TYPE_JSON:
                    self.command(decode_json(payload))
                elif kind == TYPE_PCM:
                    if self.play_buffer is None:
                        raise ValueError("Unexpected speaker PCM")
                    if len(self.play_buffer) + len(payload) > self.MAX_PLAY_BYTES:
                        raise ValueError("Speaker PCM exceeds buffer limit")
                    self.play_buffer.extend(payload)
                elif kind == TYPE_FINISH:
                    self._finish_playback()
                else:
                    raise ValueError("Invalid frame type")
        except (socket.error, OSError, EOFError):
            log.info("Backend disconnected")
        except Exception:
            log.exception("Backend connection error")
        finally:
            try:
                self.audio_client.stop()
            finally:
                self.client = None
                self._clear_playback()

    def start(self):
        try:
            self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server.bind((self.host, self.port))
            self.server.listen(1)
            self.server.settimeout(0.5)
            log.info("Bridge listening on %s:%s", *self.server.getsockname())
            self.connection.start()
            with self._close_lock:
                if self._closed:
                    return
                self._led_worker = threading.Thread(
                    target=self._update_recording_leds, name="pepper-recording-leds"
                )
                self._led_worker.daemon = True
                self._led_worker.start()
            while not self._closed:
                try:
                    client, _ = self.server.accept()
                except socket.timeout:
                    continue
                try:
                    _configure_client_socket(client)
                    self.serve_client(client)
                finally:
                    client.close()
        except (OSError, socket.error):
            if not self._closed:
                raise
        finally:
            self.close()

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self.connection.request_stop()
        with self._led_updates:
            self._led_updates.notify()
        for sock in (self.client, self.server):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except socket.error:
                    pass
                sock.close()
        try:
            self.audio_client.stop()
        except Exception:
            log.exception("Failed to stop Pi audio client")
        finally:
            self.connection.close()
            if self._led_worker is not None:
                self._led_worker.join(2.0)
