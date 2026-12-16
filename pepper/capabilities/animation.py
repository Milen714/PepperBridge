import logging
import random
import threading
import time

from assets.pepper_animations import ANIMATIONS

log = logging.getLogger(__name__)


class AnimationCapability(object):
    """Schedule gestures without blocking the bridge's socket reader."""

    def __init__(self, animation_player, coordinator, behavior_manager=None):
        self.animation_player = animation_player
        self.behavior_manager = behavior_manager
        self.coordinator = coordinator
        self.animations = ANIMATIONS
        self._lock = threading.Lock()
        self._operation = None
        self._closed = False
        self._indices = {}

    def resolve_variant(self, action):
        variants = self.animations.get(action)
        if not variants:
            raise ValueError("Unsupported gesture: %s" % action)
        with self._lock:
            index = self._indices.get(action, 0)
        return variants[index % len(variants)], index

    def mark_variant_completed(self, action, index):
        with self._lock:
            self._indices[action] = index + 1

    def execute(self, action):
        variants = self.animations.get(action)
        if not variants:
            raise ValueError("Unsupported gesture: %s" % action)
        with self._lock:
            if self._closed:
                raise RuntimeError("Animation capability is closed")
            if self._operation is not None:
                return {
                    "status": "busy",
                    "action": action,
                    "message": "Gesture already in progress",
                }
            active = self.coordinator.active_name()
            if active is not None:
                return {
                    "status": "busy",
                    "action": action,
                    "message": "Cannot start animation while %s is active" % active,
                }
            token = self.coordinator.acquire("animation")
            index = self._indices.get(action, 0)
            animation = variants[index % len(variants)]
            operation = {
                "action": action,
                "animation": animation,
                "index": index,
                "token": token,
                "cancel": threading.Event(),
                "worker": None,
            }
            self._operation = operation
            try:
                # ALAnimationPlayer is a NAOqi 2 service. Its legacy ALProxy
                # exposes run(), but not the generic wait()/stop() task methods.
                # Keep its blocking run call off the TCP reader thread.
                worker = threading.Thread(target=self._run, args=(operation,))
                worker.daemon = True
                operation["worker"] = worker
                worker.start()
            except Exception:
                operation["cancel"].set()
                self._operation = None
                self.coordinator.release(token)
                raise
        log.info("Started Pepper animation %s", animation)
        return {
            "status": "success",
            "action": action,
            "animation": animation,
            "execution": "started",
        }

    def _run(self, operation):
        try:
            # ALAnimationPlayer.run blocks until the animation finishes.
            self.animation_player.run(operation["animation"])
            if operation["cancel"].is_set():
                log.info("Pepper animation cancelled: %s", operation["animation"])
            else:
                self._indices[operation["action"]] = operation["index"] + 1
                log.info("Pepper animation completed: %s", operation["animation"])
        except Exception:
            if operation["cancel"].is_set():
                log.info("Pepper animation stopped: %s", operation["animation"])
            else:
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

    def close(self, connected=True):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            operation = self._operation
            if operation is None or operation.get("test"):
                return
            operation["cancel"].set()
            worker = operation["worker"]
            animation = operation["animation"]
        if not connected:
            return
        if self.behavior_manager is not None:
            try:
                self.behavior_manager.stopBehavior(animation)
                log.info("Requested cancellation of Pepper animation %s", animation)
            except Exception:
                log.exception("Could not stop Pepper animation %s", animation)
        else:
            log.warning(
                "ALBehaviorManager is unavailable; cannot stop animation %s",
                animation,
            )
        if worker is not None and worker.is_alive():
            worker.join(1.0)
            if worker.is_alive():
                log.warning("Animation monitor did not stop before shutdown")
