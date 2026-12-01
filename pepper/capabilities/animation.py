import logging
import random
import threading
import time

from assets.pepper_animations import ANIMATIONS

log = logging.getLogger(__name__)


class AnimationCapability(object):
    """Schedule gestures without blocking the bridge's socket reader."""

    def __init__(self, animation_player, coordinator):
        self.animation_player = animation_player
        self.coordinator = coordinator
        self.animations = ANIMATIONS
        self._lock = threading.Lock()
        self._operation = None
        self._closed = False
        self._indices = {}

    def execute(self, action):
        variants = self.animations.get(action)
        if not variants:
            raise ValueError("Unsupported gesture: %s" % action)
        with self._lock:
            if self._closed:
                raise RuntimeError("Animation capability is closed")
            if self._operation is not None:
                raise RuntimeError("Gesture already in progress")
            token = self.coordinator.acquire("animation")
            index = self._indices.get(action, 0)
            animation = variants[index % len(variants)]
            try:
                task_id = self.animation_player.post.run(animation)
                if not task_id:
                    raise RuntimeError("NAOqi did not start the animation task")
            except Exception:
                self.coordinator.release(token)
                log.exception("Could not start animation %s", animation)
                raise
            operation = {
                "action": action,
                "animation": animation,
                "index": index,
                "task_id": task_id,
                "token": token,
                "cancel": threading.Event(),
                "worker": None,
            }
            self._operation = operation
            try:
                worker = threading.Thread(target=self._watch, args=(operation,))
                worker.daemon = True
                operation["worker"] = worker
                worker.start()
            except Exception:
                operation["cancel"].set()
                try:
                    self.animation_player.stop(task_id)
                except Exception:
                    log.exception("Could not stop animation after monitor startup failure")
                self._operation = None
                self.coordinator.release(token)
                raise
        log.info("Started Pepper animation %s (task %s)", animation, task_id)
        return {
            "status": "success",
            "action": action,
            "animation": animation,
            "execution": "started",
        }

    def _watch(self, operation):
        task_id = operation["task_id"]
        try:
            # NAOqi's post call returns a task ID; wait here, away from the TCP
            # reader, so task failures surface and variant selection is reliable.
            timed_out = self.animation_player.wait(task_id, 0)
            if timed_out:
                raise RuntimeError("NAOqi animation task wait timed out")
            if operation["cancel"].is_set():
                log.info("Pepper animation cancelled: %s", operation["animation"])
            else:
                self._indices[operation["action"]] = operation["index"] + 1
                log.info("Pepper animation completed: %s", operation["animation"])
        except Exception:
            log.exception("Pepper animation failed: %s", operation["animation"])
        finally:
            with self._lock:
                if self._operation is operation:
                    self._operation = None
            self.coordinator.release(operation["token"])

    def execute_random(self):
        return self.execute(random.choice(list(self.animations.keys())))

    def test_all(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("Animation capability is closed")
            if self._operation is not None:
                raise RuntimeError("Gesture already in progress")
            token = self.coordinator.acquire("animation catalog test")
            self._operation = {"test": True}
        try:
            for action, variants in self.animations.items():
                log.info("Testing animation action %s", action)
                for animation in variants:
                    log.info("Playing animation %s", animation)
                    self.animation_player.run(animation)
                    time.sleep(1)
                time.sleep(2)
        finally:
            with self._lock:
                self._operation = None
            self.coordinator.release(token)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            operation = self._operation
            if operation is None or operation.get("test"):
                return
            operation["cancel"].set()
            worker = operation["worker"]
            task_id = operation["task_id"]
        try:
            self.animation_player.stop(task_id)
            log.info("Requested cancellation of Pepper animation task %s", task_id)
        except Exception:
            log.exception("Could not stop Pepper animation task %s", task_id)
        if worker is not None and worker.is_alive():
            worker.join(3.0)
            if worker.is_alive():
                log.warning("Animation monitor did not stop before shutdown")
