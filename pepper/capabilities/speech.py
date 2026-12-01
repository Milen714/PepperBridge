import logging
import threading

log = logging.getLogger(__name__)


class SpeechCapability(object):
    def __init__(self, motion, posture, tts, animated_speech,
                 speaking_movement, awareness, audio):
        self.motion = motion
        self.posture = posture
        self.tts = tts
        self.animated_speech = animated_speech
        self.speaking_movement = speaking_movement
        self.awareness = awareness
        self.audio = audio
        self._lock = threading.Lock()
        self._task_ids = []

    def speak(self, text="Hello! Nice to meet you.", audio_buffer=None):
        try:
            self.motion.wakeUp()
            self.posture.goToPosture("StandInit", 0.4)
            self.awareness.start_looking_at_user()
            self.tts.setVolume(0.0)
            self.animated_speech.setBodyLanguageMode(2)
            self.speaking_movement.setEnabled(True)
            if not isinstance(text, unicode):
                text = text.decode("utf-8")
            task_id = self.animated_speech.post.say(text.encode("utf-8"))
            with self._lock:
                active_tasks = []
                for previous_id in self._task_ids:
                    try:
                        if self.animated_speech.isRunning(previous_id):
                            active_tasks.append(previous_id)
                    except Exception:
                        log.debug("Could not inspect speech task %s", previous_id)
                self._task_ids = active_tasks + [task_id]
            if audio_buffer:
                self.play_raw_audio_buffer(audio_buffer)
        except Exception:
            log.exception("Pepper speech failed")
            try:
                self.awareness.stop_looking_at_user()
            except Exception:
                log.exception("Failed to stop awareness")
            raise

    def close(self):
        with self._lock:
            task_ids = self._task_ids
            self._task_ids = []
        for task_id in task_ids:
            try:
                if self.animated_speech.isRunning(task_id):
                    self.animated_speech.stop(task_id)
            except Exception:
                log.exception("Failed to stop animated speech task %s", task_id)

    def play_raw_audio_buffer(self, raw_bytes):
        log.info("Playing raw PCM buffer through Pepper (%s bytes)", len(raw_bytes))
        chunk_size_bytes = 4000 * 4
        for offset in range(0, len(raw_bytes), chunk_size_bytes):
            byte_chunk = raw_bytes[offset:offset + chunk_size_bytes]
            frames = len(byte_chunk) // 4
            self.audio.sendRemoteBufferToOutput(int(frames), str(byte_chunk))
