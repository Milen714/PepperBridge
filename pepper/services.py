"""Create and own the NAOqi service proxies used by Pepper capabilities."""
import logging
import os

from naoqi import ALProxy

log = logging.getLogger(__name__)

SERVICE_NAMES = {
    "motion": "ALMotion",
    "posture": "ALRobotPosture",
    "tts": "ALTextToSpeech",
    "animated_speech": "ALAnimatedSpeech",
    "speaking_movement": "ALSpeakingMovement",
    "awareness": "ALBasicAwareness",
    "tablet": "ALTabletService",
    "audio": "ALAudioDevice",
    "memory": "ALMemory",
    "animation_player": "ALAnimationPlayer",
    "behavior_manager": "ALBehaviorManager",
    "leds": "ALLeds",
}


def env_enabled(name, default=True):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "no", "off")


class PepperServices(object):
    """Central owner for ALProxy connections; capabilities receive proxies."""

    REQUIRED = (
        "motion", "posture", "tts", "animated_speech", "speaking_movement",
        "awareness", "memory", "animation_player",
    )

    def __init__(self, ip, port=9559, leds_enabled=None):
        self.ip = ip
        self.port = int(port)
        self.leds_enabled = (
            env_enabled("PEPPER_LEDS_ENABLED", True)
            if leds_enabled is None else bool(leds_enabled)
        )
        self.proxies = {}
        for key in self.REQUIRED:
            self.proxies[key] = self._connect(key, required=True)
        # Tablet support is not used by the bridge and must not prevent startup.
        self.proxies["tablet"] = self._connect("tablet", required=False)
        # ALAnimationPlayer.run is blocking in the legacy ALProxy API, while
        # ALBehaviorManager provides a targeted way to stop that behavior.
        self.proxies["behavior_manager"] = self._connect(
            "behavior_manager", required=False
        )
        
        self.proxies["leds"] = (
            self._connect("leds", required=False) if self.leds_enabled else None
        )
        self.proxies["audio"] = (
            self._connect("audio", required=False) if self.leds_enabled else None
        )

    def _connect(self, key, required):
        service_name = SERVICE_NAMES[key]
        try:
            proxy = ALProxy(service_name, self.ip, self.port)
        except Exception as exc:
            if required:
                log.exception("Could not initialize required NAOqi service %s", service_name)
                raise RuntimeError(
                    "Could not initialize required NAOqi service %s: %s" %
                    (service_name, exc)
                )
            log.warning("Optional NAOqi service %s unavailable: %s", service_name, exc)
            return None
        log.info("Connected to NAOqi service %s at %s:%s", service_name, self.ip, self.port)
        return proxy

    def get(self, key):
        return self.proxies.get(key)
