"""Deterministic proximity-zone and dwell state machine for kiosk standby."""

from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass(frozen=True)
class RadarTrigger:
    tool: str
    zone: str
    distance_cm: int | None
    dwell_seconds: float


class ZoneTracker:
    """Turn continuous LD2410 presence snapshots into debounced standby triggers."""

    def __init__(
        self,
        *,
        far_dwell_sec: float = 1.5,
        near_dwell_sec: float = 2.0,
        action_cooldown_sec: float = 12.0,
        absent_reset_sec: float = 5.0,
        trigger_retry_sec: float = 3.0,
    ) -> None:
        self.far_dwell_sec = float(far_dwell_sec)
        self.near_dwell_sec = float(near_dwell_sec)
        self.action_cooldown_sec = float(action_cooldown_sec)
        self.absent_reset_sec = float(absent_reset_sec)
        self.trigger_retry_sec = float(trigger_retry_sec)

        self.stage: str = "idle"
        self.zone: str = "absent"
        self.distance_cm: int | None = None
        self.available: bool = False
        self._zone_entered_at: float | None = None
        self._absent_since: float | None = None
        self._last_action_at: float = float("-inf")
        self._last_trigger_at: float = float("-inf")

    @staticmethod
    def _dwell_group(zone: str) -> str:
        return "near" if zone in ("near", "close") else zone

    def reset(self) -> None:
        self.stage = "idle"
        self.zone = "absent"
        self.distance_cm = None
        self._zone_entered_at = None
        self._absent_since = None
        self._last_action_at = float("-inf")
        self._last_trigger_at = float("-inf")

    def record_action(self, tool: str, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else float(now)
        self._last_action_at = now
        if tool == "greet_visitor":
            if self.stage == "idle":
                self.stage = "greeted"
        elif tool == "introduce_pepper":
            self.stage = "invited"
        elif tool == "decline_and_goodbye":
            self.stage = "dismissed"
        elif tool == "start_conversation":
            self.stage = "idle"

    def update(
        self,
        snapshot: dict,
        *,
        now: float | None = None,
        allow_triggers: bool = True,
    ) -> RadarTrigger | None:
        now = time.monotonic() if now is None else float(now)
        self.available = bool(snapshot.get("available", False))
        new_zone = str(snapshot.get("zone") or ("near" if snapshot.get("present") else "absent"))
        raw_dist = snapshot.get("distance_cm")
        try:
            self.distance_cm = int(raw_dist) if raw_dist is not None else None
        except (TypeError, ValueError):
            self.distance_cm = None

        if not self.available:
            self.zone = "absent"
            self.distance_cm = None
            self._zone_entered_at = None
            if self._absent_since is None:
                self._absent_since = now
            elif (now - self._absent_since) >= self.absent_reset_sec:
                self.stage = "idle"
            return None

        prev_group = self._dwell_group(self.zone)
        new_group = self._dwell_group(new_zone)
        if new_zone != self.zone:
            self.zone = new_zone
        if new_group != prev_group or self._zone_entered_at is None:
            self._zone_entered_at = now

        if self.zone == "absent":
            if self._absent_since is None:
                self._absent_since = now
            elif (now - self._absent_since) >= self.absent_reset_sec:
                self.stage = "idle"
            return None

        self._absent_since = None
        if not allow_triggers or self.stage in ("invited", "dismissed"):
            return None
        if (now - self._last_action_at) < self.action_cooldown_sec:
            return None
        if (now - self._last_trigger_at) < self.trigger_retry_sec:
            return None

        entered_at = now if self._zone_entered_at is None else self._zone_entered_at
        dwell = now - entered_at

        if self.zone in ("near", "close") and dwell >= self.near_dwell_sec:
            if self.stage in ("idle", "greeted"):
                self._last_trigger_at = now
                return RadarTrigger(
                    tool="introduce_pepper",
                    zone=self.zone,
                    distance_cm=self.distance_cm,
                    dwell_seconds=round(dwell, 2),
                )

        if self.zone == "far" and dwell >= self.far_dwell_sec and self.stage == "idle":
            self._last_trigger_at = now
            return RadarTrigger(
                tool="greet_visitor",
                zone=self.zone,
                distance_cm=self.distance_cm,
                dwell_seconds=round(dwell, 2),
            )

        return None
