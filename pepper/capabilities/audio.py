import logging
import threading
import time

log = logging.getLogger(__name__)


class AudioCapability(object):
    """Manage incremental PCM delivery and its Pepper activity lease."""

    def __init__(self, audio, motion, tts, leds, coordinator):
        self.audio = audio
        self.motion = motion
        self.tts = tts
        self.leds = leds
        self.coordinator = coordinator
        self._lock = threading.RLock()
        self._active = False
        self._closed = False
        self._sample_rate = None
        self._channels = None
        self._format = None
        self._deadline = 0.0
        self._active_token = None
        self._pending_token = None
        self._pending_stop = None
        self._pending_thread = None

    @property
    def active(self):
        with self._lock:
            return self._active

    def start_stream(self, sample_rate, channels, audio_format):
        if sample_rate != 48000:
            raise ValueError("Expected 48000 Hz audio, got {}".format(sample_rate))
        if channels != 2:
            raise ValueError("Expected stereo audio, got {} channels".format(channels))
        if audio_format != "s16le":
            raise ValueError("Expected s16le audio, got {}".format(audio_format))
        with self._lock:
            if self._closed:
                raise RuntimeError("Audio capability is closed")
            if self._active:
                raise RuntimeError("An audio stream is already active")
            token = self.coordinator.acquire("incremental PCM audio")
            try:
                self.motion.wakeUp()
                self.leds.set_state("speaking")
                self.tts.setVolume(0.0)
            except Exception:
                self.coordinator.release(token)
                self.leds.set_state("idle")
                raise
            self._sample_rate = sample_rate
            self._channels = channels
            self._format = audio_format
            self._deadline = time.time()
            self._active_token = token
            self._active = True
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
                self._end_stream_locked("invalid PCM block")
                raise ValueError(
                    "PCM block is not frame-aligned: {} bytes".format(len(pcm_bytes))
                )
            frame_count = len(pcm_bytes) // frame_bytes
            payload = pcm_bytes
            if not isinstance(payload, str):
                payload = str(payload)
            try:
                self.audio.sendRemoteBufferToOutput(int(frame_count), payload)
            except Exception:
                self._end_stream_locked("audio proxy error")
                log.exception("Pepper rejected an incremental audio block")
                raise
            queued_seconds = float(frame_count) / self._sample_rate
            self._deadline = max(time.time(), self._deadline) + queued_seconds

    def finish_stream(self):
        with self._lock:
            if not self._active:
                return
            self._end_stream_locked("finished")
        log.info("Finished submitting Pepper audio stream")

    def stop_stream(self):
        with self._lock:
            if not self._active:
                return
            self._end_stream_locked("stopped")
        log.info("Stopped submitting Pepper audio stream")

    def _end_stream_locked(self, reason):
        token = self._active_token
        self._active_token = None
        self._active = False
        self._sample_rate = None
        self._channels = None
        self._format = None
        delay = max(0.0, self._deadline - time.time())
        self._deadline = 0.0
        if token is not None:
            self._schedule_release_locked(token, delay, reason)

    def _schedule_release_locked(self, token, delay, reason):
        if delay <= 0:
            self.coordinator.release(token)
            self.leds.set_state("idle")
            return
        stop_event = threading.Event()
        worker = threading.Thread(
            target=self._release_after,
            args=(token, delay, stop_event, reason),
        )
        worker.daemon = True
        self._pending_token = token
        self._pending_stop = stop_event
        self._pending_thread = worker
        try:
            worker.start()
        except Exception:
            self._pending_token = None
            self._pending_stop = None
            self._pending_thread = None
            self.coordinator.release(token)
            self.leds.set_state("idle")
            log.exception("Could not start Pepper audio drain worker")

    def _release_after(self, token, delay, stop_event, reason):
        stop_event.wait(delay)
        with self._lock:
            if self._pending_token is token:
                self._pending_token = None
                self._pending_stop = None
                self._pending_thread = None
        released = self.coordinator.release(token)
        if released:
            self.leds.set_state("idle")
            log.info("Pepper audio activity %s", reason)

    def close(self, connected=True):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active_token = self._active_token
            pending_token = self._pending_token
            pending_stop = self._pending_stop
            self._active_token = None
            self._pending_token = None
            self._pending_stop = None
            self._pending_thread = None
            self._active = False
            self._sample_rate = None
            self._channels = None
            self._format = None
            self._deadline = 0.0
        if pending_stop is not None:
            pending_stop.set()
        self.coordinator.release(active_token)
        self.coordinator.release(pending_token)
        if connected:
            self.leds.set_state("idle")
