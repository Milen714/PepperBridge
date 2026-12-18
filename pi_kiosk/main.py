"""Persistent Pi kiosk standby daemon: LD2410 radar + Silero ONNX VAD + Whistle STT."""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import signal
import time

import websockets

from .transcriber import WhistleTranscriber
from .vad import FRAME_BYTES, SileroOnnxVad, SpeechSegmenter
from .zone_tracker import ZoneTracker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] pi-kiosk: %(message)s",
)
log = logging.getLogger("pi-kiosk")


class PiKioskRunner:
    def __init__(
        self,
        *,
        zone_tracker: ZoneTracker | None = None,
        vad: SileroOnnxVad | None = None,
        segmenter: SpeechSegmenter | None = None,
        transcriber: WhistleTranscriber | None = None,
    ) -> None:
        self.backend_ws_url = os.environ.get(
            "BACKEND_KIOSK_WS_URL",
            "ws://host.docker.internal:8080/kiosk/pi",
        ).strip()
        self.pi_token = os.environ.get("KIOSK_PI_TOKEN", "").strip()
        self.audio_host = os.environ.get("AUDIO_HOST", "pi-audio")
        self.standby_audio_port = int(os.environ.get("STANDBY_AUDIO_PORT", "50007"))
        self.presence_port = int(os.environ.get("PRESENCE_PORT", "50006"))
        self.presence_url = f"http://{self.audio_host}:{self.presence_port}/presence"

        self.vad_model_path = os.environ.get(
            "SILERO_VAD_MODEL_PATH",
            "/app/models/silero_vad.onnx",
        )
        self.stt_language = os.environ.get("KIOSK_STT_LANGUAGE", "en").strip() or None
        self.playback_tail_mute_sec = float(
            os.environ.get("KIOSK_PLAYBACK_TAIL_MUTE_SEC", "0.6")
        )

        self.zone_tracker = zone_tracker or ZoneTracker(
            far_dwell_sec=float(os.environ.get("KIOSK_FAR_DWELL_SEC", "1.5")),
            near_dwell_sec=float(os.environ.get("KIOSK_NEAR_DWELL_SEC", "2.0")),
            action_cooldown_sec=float(os.environ.get("KIOSK_ACTION_COOLDOWN_SEC", "12.0")),
            absent_reset_sec=float(os.environ.get("KIOSK_ABSENT_RESET_SEC", "5.0")),
        )
        if segmenter is not None:
            self.vad = vad
            self.segmenter = segmenter
        else:
            self.vad = vad or SileroOnnxVad(self.vad_model_path)
            self.segmenter = SpeechSegmenter(
                self.vad.speech_probability,
                reset_scorer=self.vad.reset,
                speech_threshold=float(os.environ.get("KIOSK_VAD_THRESHOLD", "0.55")),
                min_speech_ms=float(os.environ.get("KIOSK_MIN_SPEECH_MS", "300")),
                min_silence_ms=float(os.environ.get("KIOSK_MIN_SILENCE_MS", "1100")),
                max_speech_ms=float(os.environ.get("KIOSK_MAX_SPEECH_MS", "8000")),
            )
        self.transcriber = transcriber or WhistleTranscriber(language=self.stt_language)

        self.mode = "paused"
        self.pepper_speaking = False
        self.mute_until = 0.0
        self._stop_event = asyncio.Event()
        self._ws = None
        self._ws_send_lock = asyncio.Lock()
        self._presence_conn: http.client.HTTPConnection | None = None

    def request_stop(self) -> None:
        self._stop_event.set()

    async def _send_json(self, payload: dict) -> None:
        ws = self._ws
        if ws is None:
            return
        async with self._ws_send_lock:
            if self._ws is ws:
                await ws.send(json.dumps(payload))

    def _close_presence_conn(self) -> None:
        conn = self._presence_conn
        self._presence_conn = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _fetch_presence(self) -> dict:
        last_exc: Exception | None = None
        for _ in range(2):
            conn = self._presence_conn
            if conn is None:
                conn = http.client.HTTPConnection(
                    self.audio_host, self.presence_port, timeout=1.5
                )
                self._presence_conn = conn
            try:
                conn.request("GET", "/presence", headers={"Connection": "keep-alive"})
                response = conn.getresponse()
                body = response.read()
                if response.status != 200:
                    raise RuntimeError(f"Presence HTTP {response.status}")
                if response.will_close:
                    self._close_presence_conn()
                return json.loads(body.decode("utf-8"))
            except Exception as exc:
                last_exc = exc
                self._close_presence_conn()
        assert last_exc is not None
        raise last_exc

    async def _backend_ws_loop(self) -> None:
        backoff = 1.0
        headers = (
            {"Authorization": f"Bearer {self.pi_token}"} if self.pi_token else None
        )
        while not self._stop_event.is_set():
            try:
                log.info("Connecting to backend kiosk WS: %s", self.backend_ws_url)
                async with websockets.connect(
                    self.backend_ws_url,
                    additional_headers=headers,
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    self._ws = ws
                    backoff = 1.0
                    log.info("Connected to backend kiosk WS")
                    async for raw in ws:
                        await self._handle_backend_message(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "Backend kiosk WS disconnected (%s); retrying in %.1fs",
                    exc,
                    backoff,
                )
            finally:
                self._ws = None
                self.mode = "paused"
                self.pepper_speaking = False
                self.segmenter.reset()

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2.0, 10.0)

    async def _handle_backend_message(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(data, dict):
            return

        msg_type = data.get("type")
        if msg_type == "set_mode":
            new_mode = "standby" if data.get("mode") == "standby" else "paused"
            if new_mode != self.mode:
                log.info("Kiosk mode changed: %s -> %s", self.mode, new_mode)
                self.mode = new_mode
                self.segmenter.reset()
                if new_mode == "standby":
                    self.zone_tracker.reset()
        elif msg_type == "playback_state":
            speaking = bool(data.get("speaking", False))
            self.pepper_speaking = speaking
            if speaking:
                self.segmenter.reset()
            else:
                self.mute_until = time.monotonic() + self.playback_tail_mute_sec
        elif msg_type == "action_applied":
            tool = data.get("tool")
            if isinstance(tool, str) and tool:
                self.zone_tracker.record_action(tool)

    async def _radar_loop(self) -> None:
        last_telemetry_at = 0.0
        last_telemetry_state = None
        while not self._stop_event.is_set():
            try:
                snapshot = await asyncio.to_thread(self._fetch_presence)
            except Exception as exc:
                log.debug("Presence poll failed: %s", exc)
                snapshot = {"available": False, "present": False, "zone": "absent"}

            allow_triggers = (
                self._ws is not None
                and self.mode == "standby"
                and not self.pepper_speaking
                and time.monotonic() >= self.mute_until
            )
            trigger = self.zone_tracker.update(
                snapshot,
                allow_triggers=allow_triggers,
            )

            now = time.monotonic()
            state_key = (
                self.zone_tracker.zone,
                self.zone_tracker.stage,
                self.mode,
                self.pepper_speaking,
            )
            if self._ws is not None and (
                state_key != last_telemetry_state or (now - last_telemetry_at) >= 1.0
            ):
                last_telemetry_state = state_key
                last_telemetry_at = now
                try:
                    await self._send_json(
                        {
                            "type": "telemetry",
                            "zone": self.zone_tracker.zone,
                            "distance_cm": self.zone_tracker.distance_cm,
                            "available": self.zone_tracker.available,
                            "stage": self.zone_tracker.stage,
                            "listening": allow_triggers and self.zone_tracker.zone != "absent",
                        }
                    )
                except Exception:
                    pass

            if trigger is not None:
                log.info(
                    "Radar trigger: tool=%s zone=%s dist=%s dwell=%.1fs",
                    trigger.tool,
                    trigger.zone,
                    trigger.distance_cm,
                    trigger.dwell_seconds,
                )
                try:
                    await self._send_json(
                        {
                            "type": "tool_call",
                            "source": "radar",
                            "tool": trigger.tool,
                            "zone": trigger.zone,
                            "distance_cm": trigger.distance_cm,
                        }
                    )
                except Exception as exc:
                    log.warning("Failed to send radar tool_call: %s", exc)

            await asyncio.sleep(0.25)

    async def _transcribe_and_send(self, utterance) -> None:
        try:
            transcript = await asyncio.to_thread(
                self.transcriber.transcribe,
                utterance,
            )
            if (
                not transcript
                or self.mode != "standby"
                or self.pepper_speaking
                or time.monotonic() < self.mute_until
            ):
                return
            await self._send_json(
                {
                    "type": "speech",
                    "transcript": transcript,
                    "zone": self.zone_tracker.zone,
                    "distance_cm": self.zone_tracker.distance_cm,
                    "stage": self.zone_tracker.stage,
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Standby transcription failed")

    async def _audio_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._ws is None or self.mode != "standby":
                await asyncio.sleep(0.2)
                continue

            reader = None
            writer = None
            transcribe_task: asyncio.Task | None = None
            try:
                reader, writer = await asyncio.open_connection(
                    self.audio_host, self.standby_audio_port
                )
                log.info(
                    "Connected to pi-audio standby stream %s:%d",
                    self.audio_host,
                    self.standby_audio_port,
                )
                self.segmenter.reset()
                was_muted = True

                while (
                    not self._stop_event.is_set()
                    and self.mode == "standby"
                    and self._ws is not None
                ):
                    try:
                        frame = await asyncio.wait_for(
                            reader.readexactly(FRAME_BYTES),
                            timeout=1.0,
                        )
                    except asyncio.TimeoutError:
                        continue

                    transcribing = transcribe_task is not None and not transcribe_task.done()
                    muted = (
                        transcribing
                        or self.pepper_speaking
                        or time.monotonic() < self.mute_until
                        or self.zone_tracker.zone == "absent"
                    )
                    if muted:
                        if not was_muted:
                            self.segmenter.reset()
                            was_muted = True
                        continue
                    was_muted = False

                    utterance = self.segmenter.feed_pcm16(frame)
                    if utterance is None:
                        continue

                    # Keep draining TCP chunks while Whistle runs in a worker thread.
                    was_muted = True
                    transcribe_task = asyncio.create_task(
                        self._transcribe_and_send(utterance),
                        name="standby-transcribe",
                    )
            except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
                log.info("Standby audio stream closed (%s); waiting before retry", exc)
                await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Unhandled error in standby audio loop")
                await asyncio.sleep(1.0)
            finally:
                if transcribe_task is not None and not transcribe_task.done():
                    transcribe_task.cancel()
                    try:
                        await transcribe_task
                    except asyncio.CancelledError:
                        pass
                self.segmenter.reset()
                if writer is not None:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass

    async def run(self) -> None:
        log.info(
            "Pre-loading Cactus Whistle STT (lang=%s)...",
            self.stt_language or "auto",
        )
        await asyncio.to_thread(self.transcriber.load)
        log.info("Pi kiosk ready")

        tasks = [
            asyncio.create_task(self._backend_ws_loop(), name="backend-ws"),
            asyncio.create_task(self._radar_loop(), name="radar-loop"),
            asyncio.create_task(self._audio_loop(), name="audio-loop"),
        ]
        try:
            await self._stop_event.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._close_presence_conn()


def main() -> None:
    runner = PiKioskRunner()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, runner.request_stop)
        except NotImplementedError:
            pass
    try:
        loop.run_until_complete(runner.run())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
