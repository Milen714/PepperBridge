"""Public Pepper-facing facade for NAOqi operations."""
import logging
import threading

from assets.pepper_animations import ANIMATIONS
from pepper.activity import ActivityCoordinator
from pepper.capabilities.animation import AnimationCapability
from pepper.capabilities.audio import AudioCapability
from pepper.capabilities.awareness import AwarenessCapability
from pepper.capabilities.leds import LedCapability
from pepper.capabilities.presence import PresenceCapability
from pepper.capabilities.speech import SpeechCapability
from pepper.services import PepperServices

log = logging.getLogger(__name__)


class PepperController(object):
    """Own NAOqi proxies and coordinate focused Pepper capabilities."""

    ANIMATIONS = ANIMATIONS

    def __init__(self, ip, port=9559, presence_source="pepper",
                 radar_client=None, leds_enabled=None, on_connection_lost=None):
        self.ip = ip
        self.port = int(port)
        presence_source = PresenceCapability.validate_source(presence_source)
        self._closed = False
        self._close_lock = threading.Lock()
        self.services = PepperServices(
            ip, self.port, leds_enabled, on_connection_lost=on_connection_lost
        )
        try:
            self._initialize_capabilities(presence_source, radar_client)
        except Exception:
            self.services.close()
            raise

    def _initialize_capabilities(self, presence_source, radar_client):
        self.presence = PresenceCapability(
            source=presence_source,
            memory=self.services.get("memory"),
            radar_client=radar_client,
        )
        self.activities = ActivityCoordinator()
        self.awareness = AwarenessCapability(self.services.get("awareness"))
        self.leds = LedCapability(self.services.get("leds"))
        self.audio = AudioCapability(
            self.services.get("audio"), self.services.get("motion"),
            self.services.get("tts"), self.leds, self.activities
        )
        self.speech = SpeechCapability(
            self.services.get("motion"), self.services.get("posture"),
            self.services.get("tts"), self.services.get("animated_speech"),
            self.services.get("speaking_movement"), self.awareness,
            self.services.get("audio"), self.activities
        )
        self.animation = AnimationCapability(
            self.services.get("animation_player"), self.activities,
            self.services.get("behavior_manager")
        )

    def start_looking_at_user(self):
        return self.awareness.start_looking_at_user()

    def stop_looking_at_user(self):
        return self.awareness.stop_looking_at_user()

    def speak(self, text="Hello! Nice to meet you.", audio_buffer=None,
              wait_for_completion=False):
        return self.speech.speak(text, audio_buffer, wait_for_completion)

    def play_animated_audio(self, action, audio_buffer, wait_for_completion=True):
        animation_path, index = self.animation.resolve_variant(action)
        return self.speech.play_animated_audio(
            self.services.get("animation_player"),
            animation_path,
            audio_buffer,
            wait_for_completion=wait_for_completion,
            on_animation_complete=lambda: self.animation.mark_variant_completed(
                action, index
            ),
        )

    def play_raw_audio_buffer(self, raw_bytes):
        return self.speech.play_raw_audio_buffer(raw_bytes)

    def open_tablet_webpage(self, url):
        tablet = self.services.get("tablet")
        if tablet is None:
            raise RuntimeError("NAOqi service ALTabletService is unavailable")
        return tablet.showWebview(url)

    def is_person_present(self, max_distance=2.0):
        return self.presence.is_person_present(max_distance)

    def set_led_state(self, state):
        return self.leds.set_state(state)

    def start_audio_stream(self, sample_rate, channels, audio_format):
        return self.audio.start_stream(sample_rate, channels, audio_format)

    def write_audio(self, pcm_bytes):
        return self.audio.write(pcm_bytes)

    def finish_audio_stream(self):
        return self.audio.finish_stream()

    def stop_audio_stream(self):
        return self.audio.stop_stream()

    def execute_animation(self, action):
        return self.animation.execute(action)

    def execute_random_animation(self):
        return self.animation.execute_random()

    def test_animation_list(self):
        return self.animation.test_all()

    def stop(self):
        return self.close()

    def check_connection(self):
        self.services.check_connection()

    def _begin_close(self):
        with self._close_lock:
            if self._closed:
                return False
            self._closed = True
            return True

    def abort_connection(self):
        if not self._begin_close():
            return
        self.activities.close()
        self.speech.close(connected=False)
        self.animation.close(connected=False)
        self.awareness.close(connected=False)
        self.leds.close(connected=False)
        self.services.close()
        self.audio.close(connected=False)

    def close(self):
        if not self._begin_close():
            return
        self.services.begin_shutdown()
        self.activities.close()
        try:
            self.audio.close()
            self.animation.close()
            self.speech.close()
            self.awareness.close()
            self.leds.close()
            try:
                self.services.get("motion").rest()
            except Exception:
                log.exception("Failed to rest Pepper during shutdown")
        finally:
            self.services.close()
