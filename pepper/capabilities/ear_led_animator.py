
import threading
import math
import logging

log = logging.getLogger(__name__)


class EarLedAnimator(object):
    STATES = (
        "idle",
        "listening",
        "thinking",
        "speaking",
        "off"
    )

    def __init__(self, leds):
        if leds is None:
            raise ValueError("EarLedAnimator requires a shared ALLeds proxy")
        self.leds = leds

        self._state = "idle"
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._close_lock = threading.Lock()
        self._closed = False

        self._thread = threading.Thread(target=self._animate)
        self._thread.daemon = True
        self._thread.start()

    def _create_groups(self):
        # Each custom group controls one LED at the same angle on each ear.
        for i in range(10):
            if self._stop.is_set():
                return
            degrees = i * 36
            names = [
                "Ears/Led/Left/{}Deg/Actuator/Value".format(degrees),
                "Ears/Led/Right/{}Deg/Actuator/Value".format(degrees)
            ]
            self.leds.createGroup(
                "CompanionEarPair{}".format(i),
                names
            )

    def set_state(self, state):
        if state not in self.STATES:
            raise ValueError(
                "Unknown LED state: {}".format(state)
            )

        with self._cond:
            self._state = state
            self._cond.notify_all()

    def get_state(self):
        with self._cond:
            return self._state

    def _animate(self):
        try:
            self._create_groups()
        except Exception:
            if not self._stop.is_set():
                log.exception("Could not initialize ear LED groups")
            return
        previous_state = None
        step = 0
        error_backoff = 0.0

        while not self._stop.is_set():
            state = self.get_state()

            try:
                # Reset the ear LEDs only when changing state.
                if state != previous_state:
                    self.leds.setIntensity("EarLeds", 0.0)
                    previous_state = state
                    step = 0

                    if state == "idle":
                        self.leds.setIntensity("EarLeds", 0.15)

                    elif state == "off":
                        self.leds.off("EarLeds")

                if state == "listening":
                    # Smooth breathing pattern.
                    brightness = (
                        0.55 +
                        0.45 * math.sin(step * 0.12)
                    )
                    self.leds.setIntensity(
                        "EarLeds",
                        brightness
                    )
                    step += 1

                elif state == "thinking":
                    # Rotating light with a dim trailing LED.
                    current = step % 10
                    previous = (current - 1) % 10
                    older = (current - 2) % 10

                    self.leds.setIntensity(
                        "CompanionEarPair{}".format(older),
                        0.05
                    )
                    self.leds.setIntensity(
                        "CompanionEarPair{}".format(previous),
                        0.35
                    )
                    self.leds.setIntensity(
                        "CompanionEarPair{}".format(current),
                        1.0
                    )

                    step += 1

                elif state == "speaking":
                    # Alternate even and odd LED segments.
                    even = 1.0 if step % 2 == 0 else 0.15
                    odd = 0.15 if step % 2 == 0 else 1.0

                    self.leds.setIntensity(
                        "LeftEarLedsEven", even
                    )
                    self.leds.setIntensity(
                        "RightEarLedsEven", even
                    )
                    self.leds.setIntensity(
                        "LeftEarLedsOdd", odd
                    )
                    self.leds.setIntensity(
                        "RightEarLedsOdd", odd
                    )

                    step += 1

                error_backoff = 0.0

            except Exception:
                if self._stop.is_set():
                    return
                log.exception("Ear LED animation failed")
                error_backoff = 0.5 if error_backoff == 0.0 else min(error_backoff * 2.0, 5.0)
                with self._cond:
                    if not self._stop.is_set():
                        self._cond.wait(error_backoff)
                continue

            if state == "listening":
                delay = 0.06
            elif state == "thinking":
                delay = 0.13
            elif state == "speaking":
                delay = 0.30
            else:
                delay = None

            with self._cond:
                if self._stop.is_set() or self._state != state:
                    continue
                self._cond.wait(delay)

    def close(self, connected=True):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        with self._cond:
            self._stop.set()
            self._cond.notify_all()
        if not connected:
            return
        self._thread.join(1.0)

        if not self._thread.is_alive():
            try:
                self.leds.off("EarLeds")
            except Exception:
                log.exception("Failed to turn off ear LEDs")
        else:
            log.warning("Ear LED animator did not stop cleanly")
