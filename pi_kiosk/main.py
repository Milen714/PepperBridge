"""Persistent Pi kiosk standby daemon connecting pi-audio, Cactus, and Backend /kiosk/pi."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
import urllib.request

import websockets

from .decision_agent import KioskDecisionAgent
from .vad import FRAME_BYTES, SileroOnnxVad, SpeechSegmenter
from .zone_tracker import ZoneTracker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] pi-kiosk: %(message)s",
)
log = logging.getLogger("pi-kiosk")


class PiKioskRunner:
    def __init__(self) -> None:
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
        self.confidence_threshold = float(
            os.environ.get("KIOSK_CONFIDENCE_THRESHOLD", "0.35")
        )
        self.playback_tail_mute_sec = float(
            os.environ.get("KIOSK_PLAYBACK_TAIL_MUTE_SEC", "0.6")
        )

        self.zone_tracker = ZoneTracker(
            far_dwell_sec=float(os.environ.get("KIOSK_FAR_DWELL_SEC", "1.5")),
            near_dwell_sec=float(os.environ.get("KIOSK_NEAR_DWELL_SEC", "2.0")),
            action_cooldown_sec=float(os.environ.get("KIOSK_ACTION_COOLDOWN_SEC", "12.0")),
            absent_reset_sec=float(os.environ.get("KIOSK_ABSENT_RESET_SEC", "5.0")),
        )
        self.vad = SileroOnnxVad(self.vad_model_path)
        self.segmenter = SpeechSegmenter(
            self.vad.speech_probability,
            reset_scorer=self.vad.reset,
            speech_threshold=float(os.environ.get("KIOSK_VAD_THRESHOLD", "0.5")),
            min_speech_ms=float(os.environ.get("KIOSK_MIN_SPEECH_MS", "300")),
            min_silence_ms=float(os.environ.get("KIOSK_MIN_SILENCE_MS", "650")),
            max_speech_ms=float(os.environ.get("KIOSK_MAX_SPEECH_MS", "8000")),
        )
        self.decision_agent = KioskDecisionAgent(
            language=self.stt_language,
            confidence_threshold=self.confidence_threshold,
        )

        self.mode = "paused"
        self.pepper_speaking = False
        self.mute_until = 0.0
        self._stop_event = asyncio.Event()
        self._ws = None
        self._ws_send_lock = asyncio.Lock()

    def request_stop(self) -> None:
        self._stop_event.set()

    async def _send_json(self, payload: dict) -> None:
        ws = self._ws
        if ws is None:
            return
        async with self._ws_send_lock:
            if self._ws is ws:
                await ws.send(json.dumps(payload))

    def _fetch_presence(self) -> dict:
        with urllib.request.urlopen(self.presence_url, timeout=1.5) as response:
            return json.loads(response.read().decode("utf-8"))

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
                            "transcript": "",
                            "initial_utterance": "",
                            "confidence": 1.0,
                            "zone": trigger.zone,
                            "distance_cm": trigger.distance_cm,
                        }
                    )
                except Exception as exc:
                    log.warning("Failed to send radar tool_call: %s", exc)

            await asyncio.sleep(0.25)

    async def _audio_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._ws is None or self.mode != "standby":
                await asyncio.sleep(0.2)
                continue

            reader = None
            writer = None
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

                while not self._stop_event.is_set() and self.mode == "standby" and self._ws is not None:
                    try:
                        frame = await asyncio.wait_for(
                            reader.readexactly(FRAME_BYTES),
                            timeout=1.0,
                        )
                    except asyncio.TimeoutError:
                        continue

                    now = time.monotonic()
                    if (
                        self.pepper_speaking
                        or now < self.mute_until
                        or self.zone_tracker.zone == "absent"
                    ):
                        self.segmenter.reset()
                        continue

                    utterance = self.segmenter.feed_pcm16(frame)
                    if utterance is None:
                        continue

                    decision = await asyncio.to_thread(
                        self.decision_agent.decide_from_audio,
                        utterance,
                    )
                    if decision is None or self.mode != "standby" or self.pepper_speaking:
                        continue

                    self.zone_tracker.record_action(decision.tool)
                    log.info(
                        "Speech decision: tool=%s conf=%.3f transcript=%r initial=%r",
                        decision.tool,
                        decision.confidence,
                        decision.transcript,
                        decision.initial_utterance,
                    )
                    await self._send_json(
                        {
                            "type": "tool_call",
                            "source": "speech",
                            "tool": decision.tool,
                            "transcript": decision.transcript,
                            "initial_utterance": decision.initial_utterance,
                            "confidence": decision.confidence,
                            "zone": self.zone_tracker.zone,
                            "distance_cm": self.zone_tracker.distance_cm,
                        }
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
                self.segmenter.reset()
                if writer is not None:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass

    async def run(self) -> None:
        log.info(
            "Pre-loading Cactus Whistle (lang=%s) + Needle 3 (threshold=%.2f)...",
            self.stt_language or "auto",
            self.confidence_threshold,
        )
        await asyncio.to_thread(self.decision_agent.load)
        log.info("Pi kiosk models loaded and ready")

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
            self.decision_agent.close()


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
