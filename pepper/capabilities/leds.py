import logging
import threading

from pepper.capabilities.ear_led_animator import EarLedAnimator

log = logging.getLogger(__name__)


class LedCapability(object):
    STATES = ("listening", "thinking", "speaking", "idle")

    def __init__(self, leds=None):
        self.leds = leds
        self.enabled = leds is not None
        self._lock = threading.Lock()
        self._closed = False
        self._state = None
        self.ear_animator = None
        if self.enabled:
            try:
                self.ear_animator = EarLedAnimator(leds)
            except Exception:
                log.exception("Could not start ear LED animation worker")

    def set_state(self, state):
        if state not in self.STATES:
            raise ValueError("Invalid LED state: {}".format(state))
        with self._lock:
            if self._closed:
                return
            self._state = state
        if not self.enabled:
            return
        try:
            if self.ear_animator is not None:
                self.ear_animator.set_state(state)
            if state == "listening":
                self.leds.on("FaceLeds")
                self.leds.fadeRGB("FaceLeds", 0x00FF00, 0.5)
            elif state == "thinking":
                self.leds.on("FaceLeds")
                self.leds.fadeRGB("FaceLeds", 0xFFFF00, 0.5)
            elif state == "speaking":
                self.leds.on("FaceLeds")
                self.leds.fadeRGB("FaceLeds", 0x0000FF, 0.5)
            else:
                self.leds.off("FaceLeds")
        except Exception:
            log.exception("Failed to set LED state")

    def close(self, connected=True):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        if self.ear_animator is not None:
            self.ear_animator.close(connected=connected)
        if connected and self.enabled:
            try:
                self.leds.off("FaceLeds")
            except Exception:
                log.exception("Failed to turn off face LEDs")
