import logging
import random
import threading
import time

from pepper_animations import ANIMATIONS

log = logging.getLogger(__name__)


class AnimationCapability(object):
    def __init__(self, animation_player, audio, activity_lock):
        self.animation_player = animation_player
        self.audio = audio
        self.activity_lock = activity_lock
        self.animations = ANIMATIONS
        self._lock = threading.Lock()
        self._thread = None
        self._closed = False
        self._indices = {}
        self._task_id = None
        self._stop = threading.Event()

    def execute(self, action):
        variants = self.animations.get(action)
        if not variants:
            raise ValueError("Unsupported gesture: %s" % action)
        if self._closed or not self._lock.acquire(False):
            raise RuntimeError("Gesture already in progress")
        activity_acquired = False
        try:
            if not self.activity_lock.acquire(False):
                raise RuntimeError("Another Pepper activity is in progress")
            activity_acquired = True
            index = self._indices.get(action, 0)
            animation = variants[index % len(variants)]
            self._stop.clear()
            task_id = self.animation_player.post.run(animation)
            self._task_id = task_id
            worker = threading.Thread(
                target=self._watch, args=(action, index, animation, task_id)
            )
            worker.daemon = True
            self._thread = worker
            try:
                worker.start()
            except Exception:
                try:
                    self.animation_player.stop(task_id)
                except Exception:
                    log.exception("Could not stop animation after monitor startup failure")
                self._task_id = None
                raise
            activity_acquired = False
            return {
                "status": "success", "action": action,
                "animation": animation, "execution": "started",
            }
        except Exception:
            if activity_acquired:
                self.activity_lock.release()
            self._lock.release()
            raise

    def _watch(self, action, index, animation, task_id):
        try:
            while not self._stop.is_set() and self.animation_player.isRunning(task_id):
                self._stop.wait(0.1)
            self._indices[action] = index + 1
            if self._stop.is_set():
                log.info("Animation stopped: %s", animation)
            else:
                log.info("Animation completed: %s", animation)
        except Exception:
            log.exception("Animation failed: %s", animation)
        finally:
            self._task_id = None
            self._thread = None
            self.activity_lock.release()
            self._lock.release()

    def execute_random(self):
        return self.execute(random.choice(list(self.animations.keys())))

    def test_all(self):
        if self._closed or not self._lock.acquire(False):
            raise RuntimeError("Gesture already in progress")
        if not self.activity_lock.acquire(False):
            self._lock.release()
            raise RuntimeError("Another Pepper activity is in progress")
        try:
            for action, variants in self.animations.items():
                log.info("Testing animation action %s", action)
                for animation in variants:
                    log.info("Playing animation %s", animation)
                    self.animation_player.run(animation)
                    time.sleep(1)
                time.sleep(2)
        finally:
            self.activity_lock.release()
            self._lock.release()

    def close(self):
        self._closed = True
        worker = self._thread
        if worker is not None and worker.is_alive():
            self._stop.set()
            task_id = self._task_id
            if task_id is not None:
                try:
                    self.animation_player.stop(task_id)
                except Exception:
                    log.exception("Could not stop active Pepper animation")
            worker.join(3.0)
            if worker.is_alive():
                log.warning("Animation did not finish before shutdown")
