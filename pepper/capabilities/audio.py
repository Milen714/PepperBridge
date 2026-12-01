import logging
import threading

log = logging.getLogger(__name__)


class AudioCapability(object):
    def __init__(self, audio, motion, tts, leds, activity_lock):
        self.audio = audio
        self.motion = motion
        self.tts = tts
        self.leds = leds
        self.activity_lock = activity_lock
        self._lock = threading.RLock()
        self._active = False
        self._sample_rate = None
        self._channels = None
        self._format = None

    @property
    def active(self):
        with self._lock:
            return self._active

    def start_stream(self, sample_rate, channels, audio_format):
        with self._lock:
            if self._active:
                raise RuntimeError("An audio stream is already active")
            if sample_rate != 48000:
                raise ValueError("Expected 48000 Hz audio, got {}".format(sample_rate))
            if channels != 2:
                raise ValueError("Expected stereo audio, got {} channels".format(channels))
            if audio_format != "s16le":
                raise ValueError("Expected s16le audio, got {}".format(audio_format))
            if not self.activity_lock.acquire(False):
                raise RuntimeError("Another Pepper activity is in progress")
            try:
                self.motion.wakeUp()
                self.leds.set_state("speaking")
                self.tts.setVolume(0.0)
                self._sample_rate = sample_rate
                self._channels = channels
                self._format = audio_format
                self._active = True
            except Exception:
                self.activity_lock.release()
                raise
            log.info("Started Pepper audio stream: %s Hz, %s channels, %s",
                     sample_rate, channels, audio_format)

    def write(self, pcm_bytes):
        if not pcm_bytes:
            return
        with self._lock:
            if not self._active:
                raise RuntimeError("No audio stream is active")
            frame_bytes = self._channels * 2
            if len(pcm_bytes) % frame_bytes:
                raise ValueError("PCM block is not frame-aligned: {} bytes".format(len(pcm_bytes)))
            frames = len(pcm_bytes) // frame_bytes
            if not isinstance(pcm_bytes, str):
                pcm_bytes = str(pcm_bytes)
            self.audio.sendRemoteBufferToOutput(int(frames), pcm_bytes)

    def finish_stream(self):
        with self._lock:
            if not self._active:
                return
            self._reset_locked()
            self.activity_lock.release()
            self.leds.set_state("idle")
            log.info("Finished Pepper audio stream")

    def stop_stream(self):
        with self._lock:
            if not self._active:
                return
            self._reset_locked()
            self.activity_lock.release()
            self.leds.set_state("idle")
            log.info("Stopped Pepper audio stream")

    def _reset(self):
        with self._lock:
            was_active = self._active
            self._reset_locked()
            if was_active:
                self.activity_lock.release()

    def _reset_locked(self):
        self._active = False
        self._sample_rate = None
        self._channels = None
        self._format = None

    def close(self):
        self._reset()
