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
        close_distance_cm=80,
        near_distance_cm=150,
        far_distance_cm=220,
        read_timeout_sec=3.0,
    ):
        self.port = port
        self.max_distance_cm = int(max_distance_cm)
        self.hold_time_sec = float(hold_time_sec)
        self.reconnect_delay_sec = float(reconnect_delay_sec)
        self.close_distance_cm = int(close_distance_cm)
        self.near_distance_cm = int(near_distance_cm)
        self.far_distance_cm = int(far_distance_cm)
        self.read_timeout_sec = float(read_timeout_sec)

        self._last_seen_time = float("-inf")
        self._last_zone_seen_time = float("-inf")
        self._last_report_time = float("-inf")
        self._distance_cm = None
        self._moving_distance_cm = None
        self._stationary_distance_cm = None
        self._target_status = "no_target"

        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._loop = None
        self._task = None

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
        with self._state_lock:
            loop = self._loop
            task = self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)

    def classify_zone(self, distance_cm, in_range):
        if not in_range or distance_cm is None or distance_cm > self.far_distance_cm:
            return "absent"
        if distance_cm <= self.close_distance_cm:
            return "close"
        if distance_cm <= self.near_distance_cm:
            return "near"
        return "far"

    def snapshot(self):
        now = time.monotonic()
        with self._state_lock:
            present = (now - self._last_seen_time) <= self.hold_time_sec
            in_zone = (now - self._last_zone_seen_time) <= self.hold_time_sec
            available = (now - self._last_report_time) <= 3.0
            distance_cm = self._distance_cm if in_zone else None
            moving_cm = self._moving_distance_cm if in_zone else None
            stationary_cm = self._stationary_distance_cm if in_zone else None
            target_status = self._target_status if in_zone else "no_target"
        return {
            "present": present,
            "available": available,
            "distance_cm": distance_cm,
            "moving_distance_cm": moving_cm,
            "stationary_distance_cm": stationary_cm,
            "target_status": target_status,
            "zone": self.classify_zone(distance_cm, in_zone),
        }

    def update_from_basic(
        self,
        *,
        target_status,
        detection_distance,
        moving_distance=None,
        stationary_distance=None,
        now=None,
    ):
        """Update internal radar telemetry from one LD2410 basic report."""
        now = time.monotonic() if now is None else float(now)
        if hasattr(target_status, "name"):
            status_name = target_status.name.lower()
            has_target = target_status != TargetStatus.NO_TARGET
        else:
            status_name = str(target_status).lower()
            has_target = status_name not in ("no_target", "none", "0", "")

        dist = int(detection_distance) if has_target and detection_distance is not None else None
        moving_cm = (
            int(moving_distance)
            if has_target and moving_distance is not None
            else None
        )
        stationary_cm = (
            int(stationary_distance)
            if has_target and stationary_distance is not None
            else None
        )
        max_zone_cm = max(self.max_distance_cm, self.far_distance_cm)
        detected_present = has_target and dist is not None and dist <= self.max_distance_cm
        detected_zone = has_target and dist is not None and dist <= max_zone_cm

        with self._state_lock:
            self._last_report_time = now
            if detected_present:
                self._last_seen_time = now
            if detected_zone:
                self._last_zone_seen_time = now
                self._distance_cm = dist
                self._moving_distance_cm = moving_cm
                self._stationary_distance_cm = stationary_cm
                self._target_status = status_name

    def _run_loop(self):
        asyncio.run(self._read_serial())

    async def _read_serial(self):
        with self._state_lock:
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
        try:
            while not self._stop_event.is_set():
                try:
                    async with LD2410(self.port, baud_rate=9600) as device:
                        log.info("LD2410 connected on %s", self.port)
                        reports = device.get_reports().__aiter__()
                        while not self._stop_event.is_set():
                            try:
                                report = await asyncio.wait_for(
                                    reports.__anext__(),
                                    timeout=self.read_timeout_sec,
                                )
                            except StopAsyncIteration:
                                log.warning("LD2410 report stream ended; reconnecting")
                                break
                            except asyncio.TimeoutError:
                                if self._stop_event.is_set():
                                    return
                                raise TimeoutError(
                                    f"No LD2410 report received in {self.read_timeout_sec:.1f}s"
                                )
                            basic = report.basic
                            if basic is None:
                                continue
                            self.update_from_basic(
                                target_status=basic.target_status,
                                detection_distance=basic.detection_distance,
                                moving_distance=getattr(basic, "moving_distance", None),
                                stationary_distance=getattr(basic, "stationary_distance", None),
                            )
                except asyncio.CancelledError:
                    if self._stop_event.is_set():
                        return
                    raise
                except Exception:
                    if self._stop_event.is_set():
                        return
                    log.exception(
                        "LD2410 read failed; retrying in %.1f seconds",
                        self.reconnect_delay_sec,
                    )
                    try:
                        await asyncio.sleep(self.reconnect_delay_sec)
                    except asyncio.CancelledError:
                        if self._stop_event.is_set():
                            return
                        raise
        finally:
            with self._state_lock:
                self._loop = None
                self._task = None
