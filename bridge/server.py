# Python 2.7 NAOqi host. One backend TCP socket, separate ESP32 TCP client.
import logging
import os
import socket
import threading

from bridge.protocol import decode_json, recv_frame, send_frame
from clients.esp32 import ESP32Client
from pepper.controller import PepperController

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("PepperBridge")

TYPE_JSON = b"J"
TYPE_PCM = b"P"
TYPE_FINISH = b"F"


class PepperBridge:
    ACTIVITY_WAIT_TIMEOUT = 120.0

    def __init__(
        self, pepper_ip, esp32_ip, host="0.0.0.0", port=9999,
        esp32_port=50005, pepper_port=9559, presence_source=None,
        audio_host="pi-audio", audio_port=50005
    ):
        self.esp32 = ESP32Client(esp32_ip, esp32_port)
        if presence_source is None:
            presence_source = os.environ.get("PRESENCE_SOURCE", "esp32")
        self.pepper = PepperController(
            pepper_ip, pepper_port, presence_source=presence_source,
            radar_client=self.esp32
        )
        self.audio_client = None
        self.host, self.port = host, int(port)
        self.server = None
        self.client = None
        self.write_lock = threading.Lock()
        self.play_buffer = None
        self.play_text = ""
        self.MAX_PLAY_BYTES = 32 * 1024 * 1024

        self._closed = False
        self._close_lock = threading.Lock()
        self.init_audio_host(audio_host, audio_port, esp32_ip)

    def init_audio_host(self, audio_host, audio_port, esp32_ip):
        audio_host = (audio_host or "").strip()
        audio_port = int(audio_port)

        if audio_host and audio_host != esp32_ip:
            self.audio_client = ESP32Client(audio_host, audio_port)
        else:
            self.audio_client = self.esp32

    def send(self, kind, payload):
        with self.write_lock:
            if self.client is None:
                return
            send_frame(self.client, kind, payload)

    def on_microphone_audio(self, data):
        try:
            self.send(b"A", data)
        except Exception:
            log.exception("Cannot forward microphone frame")
            self.audio_client.stop_microphone_recording()

    def on_microphone_end(self, error):
        try:
            self.pepper.set_led_state("idle")
        except Exception:
            log.exception("Could not reset Pepper LEDs after microphone recording")
        try:
            self.send(
                b"E",
                {"event": "pepper_recording_stopped", "error": error},
            )
        except Exception:
            log.exception("Cannot deliver microphone completion")


    def command(self, msg):
        command = msg.get("command")
        if command == "start_pepper_recording":
            log.info("Starting Pepper microphone recording")
            self.pepper.set_led_state("listening")
            # Reply before audio starts, so the backend knows what follows.
            self.send(
                b"J",
                {
                    "status": "pepper_recording_started",
                    "sample_rate": 16000,
                    "channels": 1,
                    "format": "s16le",
                },
            )
            try:
                self.audio_client.start_microphone_recording(
                    self.on_microphone_audio, self.on_microphone_end
                )
            except Exception as exc:
                self.send(
                    b"E",
                    {
                        "event": "pepper_recording_stopped",
                        "error": str(exc),
                    },
                )
                self.pepper.set_led_state("idle")
        elif command == "stop_pepper_recording":
            # Do NOT block the main reader; on_end sends the Pepper stop event.
            log.info("Stopping Pepper microphone recording")
            self.audio_client.stop_microphone_recording()
        elif command == "stream_audio":
            if self.play_buffer is not None:
                self.send(
                    b"J", {"status": "error", "message": "Playback already active"}
                )
                return
            if (
                msg.get("sample_rate") != 48000
                or msg.get("channels") != 2
                or msg.get("format") != "s16le"
            ):
                self.send(
                    b"J",
                    {"status": "error", "message": "Expected 48000 Hz stereo s16le"},
                )
                return
            self.play_buffer = bytearray()
            self.play_text = msg.get("text", "")
            self.send(b"J", {"status": "ready_for_audio"})
        elif command == "speak":
            try:
                if self.play_buffer is not None:
                    raise RuntimeError("Cannot speak while audio is buffered")
                self.pepper.set_led_state("speaking")
                self.pepper.speak(msg.get("target", ""))
                self.send(b"J", {"status": "success"})
            except Exception as exc:
                log.exception("Speak failed")
                self.send(b"J", {"status": "error", "message": str(exc)})
        elif command == "gesture":
            try:
                if self.play_buffer is not None:
                    raise RuntimeError("Cannot gesture while audio is buffered")
                log.info("Executing gesture: %s", msg.get("target"))
                result = self.pepper.execute_animation(msg.get("target"))
                self.send(b"J", result)
            except Exception as exc:
                log.exception("Gesture failed: %s", str(exc))
                self.send(b"J", {"status": "error", "message": str(exc)})

        elif command == "person_present":
            log.info("Checking for person presence...")
            try:
                # present = self.pepper.is_person_present()
                present = True
                log.info("Presence detection result: %s", present)

                self.send(b"J", {"status": "success", "present": present})

            except Exception as exc:
                log.exception("Presence detection failed")
                self.send(b"J", {"status": "error", "message": str(exc)})
        else:
            self.send(b"J", {"status": "error", "message": "Unknown command"})

    def serve_client(self, client):
        self.client = client
        try:
            while True:
                kind, payload = recv_frame(client)
                if kind == b"J":
                    self.command(decode_json(payload))
                elif kind == b"P":
                    if self.play_buffer is None:
                        raise ValueError("Unexpected speaker PCM")
                    if len(self.play_buffer) + len(payload) > self.MAX_PLAY_BYTES:
                        raise ValueError("Speaker PCM exceeds buffer limit")
                    self.play_buffer.extend(payload)
                elif kind == b"F":
                    if self.play_buffer is None:
                        raise ValueError("Unexpected playback finish")
                    samples = bytes(self.play_buffer)
                    text = self.play_text
                    self.play_buffer = None
                    self.play_text = ""
                    try:
                        active_activity = self.pepper.activities.active_name()
                        if active_activity is not None:
                            log.info(
                                "Waiting for Pepper activity %s before audio playback",
                                active_activity,
                            )
                            self.send(
                                b"J",
                                {
                                    "status": "waiting_for_activity",
                                    "activity": active_activity,
                                },
                            )
                            if not self.pepper.activities.wait_until_idle(
                                self.ACTIVITY_WAIT_TIMEOUT
                            ):
                                raise RuntimeError(
                                    "Timed out waiting for Pepper activity to finish"
                                )
                        self.pepper.speak(
                            text,
                            audio_buffer=samples,
                            wait_for_completion=True,
                        )
                        self.send(
                            b"J",
                            {
                                "status": "playback_complete",
                                "message": "Audio playback completed",
                            },
                        )
                    except Exception as exc:
                        log.exception("Speaker playback failed")
                        self.send(b"J", {"status": "error", "message": str(exc)})
                else:
                    raise ValueError("Invalid frame type")
        except (OSError, EOFError):
            log.info("Backend disconnected")
        except Exception:
            log.exception("Backend connection error")
        finally:
            self.audio_client.stop()
            self.client = None
            self.play_buffer = None
            self.play_text = ""

    def start(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((self.host, self.port))
        self.server.listen(1)
        log.info("Bridge listening on %s:%s", self.host, self.port)
        # self.macarena()
        try:
            while True:
                client, address = self.server.accept()
                client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.serve_client(client)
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
        for audio_client in (self.audio_client, self.esp32):
            if audio_client is not None:
                try:
                    audio_client.stop()
                except Exception:
                    log.exception("Failed to stop ESP32 client")
        client = self.client
        if client is not None:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except socket.error:
                pass
            try:
                client.close()
            except socket.error:
                pass
        if self.server is not None:
            try:
                self.server.close()
            except socket.error:
                pass
        self.pepper.close()
