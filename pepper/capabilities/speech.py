import logging
import threading
import time

from pepper.services import PepperConnectionError, is_connection_error

log = logging.getLogger(__name__)

try:
    _TEXT_TYPE = unicode
except NameError:
    _TEXT_TYPE = str


class SpeechCapability(object):
    """Run animated speech, optionally paired with its existing PCM buffer."""

    SAMPLE_RATE = 48000
    BYTES_PER_FRAME = 4
    CHUNK_BYTES = 4000 * BYTES_PER_FRAME

    def __init__(self, motion, posture, tts, animated_speech,
                 speaking_movement, awareness, audio, coordinator,
                 behavior_manager=None, leds=None):
        self.motion = motion
        self.posture = posture
        self.tts = tts
        self.animated_speech = animated_speech
        self.speaking_movement = speaking_movement
        self.awareness = awareness
        self.audio = audio
        self.coordinator = coordinator
        self.behavior_manager = behavior_manager
        self.leds = leds
        self._lock = threading.Lock()
        self._operation = None
        self._closed = False
        self._close_event = threading.Event()

    def speak(self, text="Hello! Nice to meet you.", audio_buffer=None,
              wait_for_completion=False):
        if audio_buffer and self.audio is None:
            raise RuntimeError("ALAudioDevice unavailable")
        activity = "animated speech with PCM" if audio_buffer else "animated speech"
        operation = self._begin(activity)
        task_id = None
        awareness_started = False
        try:
            self.motion.wakeUp()
            self._raise_if_cancelled(operation)
            self.posture.goToPosture("StandInit", 0.4)
            self._raise_if_cancelled(operation)
            self.awareness.start_looking_at_user()
            awareness_started = True
            self._raise_if_cancelled(operation)
            self.tts.setVolume(0.0 if audio_buffer else 1.0)
            self.animated_speech.setBodyLanguageMode(2)
            self.speaking_movement.setEnabled(True)
            if isinstance(text, bytes):
                text = text.decode("utf-8")
            elif not isinstance(text, _TEXT_TYPE):
                text = _TEXT_TYPE(text)
            task_id = self.animated_speech.pCall("say", text.encode("utf-8"))
            if not task_id:
                task_id = None
                raise RuntimeError("NAOqi did not start the speech task")
            with self._lock:
                operation["task_id"] = task_id
            self._raise_if_cancelled(operation)
            if audio_buffer:
                self._submit_buffer(operation, audio_buffer)
            self._start_monitor(operation)
            if wait_for_completion:
                operation["done"].wait()
                if operation["error"]:
                    raise operation["error"]
        except Exception as exc:
            log.exception("Pepper speech failed")
            if not is_connection_error(exc) and not operation["cancel"].is_set():
                if task_id is not None:
                    self._stop_task(task_id, "speech startup failed")
                self._wait_for_pcm_drain(operation)
                if awareness_started:
                    self._stop_awareness_after_error()
            self._finish(operation)
            raise

    def _stop_awareness_after_error(self):
        try:
            self.awareness.stop_looking_at_user()
        except Exception:
            log.exception("Failed to stop awareness after speech error")

    def _stop_animation(self, animation_path, reason):
        if self.behavior_manager is not None:
            try:
                self.behavior_manager.stopBehavior(animation_path)
                log.info("Stopped Pepper animation %s (%s)", animation_path, reason)
            except Exception:
                log.exception("Could not stop Pepper animation %s", animation_path)
        else:
            log.warning(
                "ALBehaviorManager is unavailable; cannot stop animation %s",
                animation_path,
            )

    @staticmethod
    def _join_worker(worker, label):
        if (
            worker is not None
            and worker is not threading.current_thread()
            and worker.is_alive()
        ):
            worker.join(1.0)
            if worker.is_alive():
                log.warning("%s did not stop cleanly", label)

    def play_animated_audio(
        self,
        animation_player,
        animation_path,
        audio_buffer,
        wait_for_completion=True,
        on_animation_complete=None,
    ):
        """Play a movement animation concurrently with raw PCM audio (no ALAnimatedSpeech)."""
        if not audio_buffer:
            raise ValueError("Animated audio playback requires non-empty PCM bytes")
        if self.audio is None:
            raise RuntimeError("ALAudioDevice unavailable")
        operation = self._begin("animated audio")
        anim_done = threading.Event()
        operation["anim_done"] = anim_done
        operation["animation_path"] = animation_path
        operation["on_animation_complete"] = on_animation_complete
        awareness_started = False

        def _run_animation():
            try:
                animation_player.run(animation_path)
                if not operation["cancel"].is_set() and on_animation_complete is not None:
                    on_animation_complete()
                log.info("Pepper concurrent animation completed: %s", animation_path)
            except Exception as exc:
                if not operation["cancel"].is_set():
                    log.exception("Pepper concurrent animation failed: %s", animation_path)
                    with self._lock:
                        if operation["error"] is None:
                            operation["error"] = exc
            finally:
                anim_done.set()

        try:
            self.motion.wakeUp()
            self._raise_if_cancelled(operation)
            self.awareness.start_looking_at_user()
            awareness_started = True
            self._raise_if_cancelled(operation)
            anim_worker = threading.Thread(target=_run_animation)
            anim_worker.daemon = True
            with self._lock:
                operation["anim_worker"] = anim_worker
            anim_worker.start()
            self._submit_buffer(operation, audio_buffer)
            self._start_monitor(operation)
            if wait_for_completion:
                operation["done"].wait()
                if operation["error"]:
                    raise operation["error"]
        except Exception as exc:
            log.exception("Pepper animated audio failed")
            was_cancelled = operation["cancel"].is_set()
            operation["cancel"].set()
            if not is_connection_error(exc) and not was_cancelled:
                anim_worker = operation.get("anim_worker")
                if anim_worker is not None:
                    if not anim_done.is_set():
                        self._stop_animation(animation_path, "animated audio failed")
                    self._join_worker(anim_worker, "Animation worker")
                self._wait_for_pcm_drain(operation)
                if awareness_started:
                    self._stop_awareness_after_error()
            self._finish(operation)
            raise

    def _begin(self, name):
        with self._lock:
            if self._closed:
                raise RuntimeError("Speech capability is closed")
            if self._operation is not None:
                raise RuntimeError("Speech operation already active")
            token = self.coordinator.acquire(name)
            operation = {
                "name": name,
                "token": token,
                "task_id": None,
                "animation_path": None,
                "anim_worker": None,
                "anim_done": None,
                "audio_deadline": 0.0,
                "cancel": threading.Event(),
                "done": threading.Event(),
                "error": None,
                "worker": None,
                "finished": False,
            }
            self._operation = operation
            return operation

    def _send_raw_audio(self, operation, raw_bytes):
        if self.audio is None:
            raise RuntimeError("ALAudioDevice unavailable")
        log.info("Submitting raw PCM buffer to Pepper (%s bytes)", len(raw_bytes))
        for offset in range(0, len(raw_bytes), self.CHUNK_BYTES):
            self._raise_if_cancelled(operation)
            byte_chunk = raw_bytes[offset:offset + self.CHUNK_BYTES]
            frames = len(byte_chunk) // self.BYTES_PER_FRAME
            self.audio.sendRemoteBufferToOutput(int(frames), bytes(byte_chunk))
            chunk_duration = float(frames) / self.SAMPLE_RATE
            operation["audio_deadline"] = (
                max(time.time(), operation["audio_deadline"]) + chunk_duration
            )

    def _submit_buffer(self, operation, raw_bytes):
        operation["audio_deadline"] = time.time()
        self._send_raw_audio(operation, raw_bytes)

    def _raise_if_cancelled(self, operation):
        if operation["cancel"].is_set():
            if operation["error"] is not None:
                raise operation["error"]
            raise RuntimeError("Speech operation was cancelled during shutdown")

    def _wait_for_pcm_drain(self, operation):
        remaining = operation["audio_deadline"] - time.time()
        if remaining > 0 and not self._close_event.is_set():
            self._close_event.wait(remaining)

    def _start_monitor(self, operation):
        worker = threading.Thread(target=self._watch, args=(operation,))
        worker.daemon = True
        with self._lock:
            if self._closed or operation["cancel"].is_set():
                raise RuntimeError("Speech capability is shutting down")
            operation["worker"] = worker
            worker.start()

    def _watch(self, operation):
        task_id = operation["task_id"]
        anim_done = operation.get("anim_done")
        try:
            while not operation["cancel"].is_set():
                speech_active = (
                    task_id is not None and
                    self.animated_speech.isRunning(task_id)
                )
                anim_active = anim_done is not None and not anim_done.is_set()
                audio_active = time.time() < operation["audio_deadline"]
                if not speech_active and not anim_active and not audio_active:
                    if task_id is not None:
                        timed_out = self.animated_speech.wait(task_id, 0)
                        if timed_out:
                            raise RuntimeError("NAOqi speech task wait timed out")
                    log.info("Pepper activity completed: %s", operation["name"])
                    return
                operation["cancel"].wait(0.1)
            log.info("Pepper activity cancelled: %s", operation["name"])
        except Exception as exc:
            with self._lock:
                if operation["error"] is None:
                    operation["error"] = exc
            log.exception("Pepper activity failed: %s", operation["name"])
            if (
                task_id is not None and not is_connection_error(exc)
                and not operation["cancel"].is_set()
            ):
                self._stop_task(task_id, "speech task failed")
        finally:
            self._finish(operation)

    def _stop_task(self, task_id, reason):
        try:
            if self.animated_speech.isRunning(task_id):
                self.animated_speech.stop(task_id)
                log.info("Stopped NAOqi speech task %s (%s)", task_id, reason)
        except Exception:
            log.exception("Could not stop NAOqi speech task %s", task_id)

    def _finish(self, operation):
        with self._lock:
            if operation["finished"]:
                return
            operation["finished"] = True
            if self._operation is operation:
                self._operation = None
            reset_leds = self.leds is not None and not self._closed
        if reset_leds:
            try:
                self.leds.set_state("idle")
            except Exception:
                log.exception("Failed to reset LEDs to idle after speech")
        self.coordinator.release(operation["token"])
        operation["done"].set()

    def close(self, connected=True):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._close_event.set()
            operation = self._operation
            if operation is None:
                return
            if not connected and operation["error"] is None:
                operation["error"] = PepperConnectionError("Pepper disconnected during speech")
            operation["cancel"].set()
            task_id = operation["task_id"]
            animation_path = operation.get("animation_path")
            anim_done = operation.get("anim_done")
            anim_worker = operation.get("anim_worker")
            worker = operation["worker"]
        if connected and task_id is not None:
            self._stop_task(task_id, "bridge shutdown")
        if connected and animation_path is not None and (anim_done is None or not anim_done.is_set()):
            self._stop_animation(animation_path, "bridge shutdown")
        if connected:
            self._join_worker(anim_worker, "Animation worker")
            self._join_worker(worker, "Speech worker")
        self._finish(operation)
