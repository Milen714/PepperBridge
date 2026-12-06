"""Background reader for the Raspberry Pi's LD2410 presence sensor."""

import asyncio
import logging
import threading
import time

from aio_ld2410 import LD2410
from aio_ld2410.models import TargetStatus

log = logging.getLogger("pi-audio.presence")


class PresenceSensor:
    def __init__(
        self,
        port="/dev/ttyAMA0",
        max_distance_cm=180,
        hold_time_sec=2.0,
        reconnect_delay_sec=2.0,
    ):
        self.port = port
        self.max_distance_cm = int(max_distance_cm)
        self.hold_time_sec = float(hold_time_sec)
        self.reconnect_delay_sec = float(reconnect_delay_sec)
        self._last_seen_time = 0.0
        self._last_report_time = 0.0
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="ld2410-reader",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self):
        self._stop_event.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)

    @property
    def is_present(self):
        with self._state_lock:
            return time.monotonic() - self._last_seen_time <= self.hold_time_sec

    @property
    def available(self):
        with self._state_lock:
            return time.monotonic() - self._last_report_time <= 3.0

    def _run_loop(self):
        asyncio.run(self._read_serial())

    async def _read_serial(self):
        while not self._stop_event.is_set():
            try:
                async with LD2410(self.port, baud_rate=9600) as device:
                    log.info("LD2410 connected on %s", self.port)
                    async for report in device.get_reports():
                        if self._stop_event.is_set():
                            return
                        basic = report.basic
                        if basic is None:
                            continue

                        now = time.monotonic()
                        detected = (
                            basic.target_status != TargetStatus.NO_TARGET
                            and basic.detection_distance <= self.max_distance_cm
                        )
                        with self._state_lock:
                            self._last_report_time = now
                            if detected:
                                self._last_seen_time = now
            except Exception:
                if self._stop_event.is_set():
                    return
                log.exception("LD2410 read failed; retrying in %.1f seconds", self.reconnect_delay_sec)
                await asyncio.sleep(self.reconnect_delay_sec)
