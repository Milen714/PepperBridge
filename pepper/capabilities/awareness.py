import logging
import threading

log = logging.getLogger(__name__)


class AwarenessCapability(object):
    def __init__(self, awareness):
        self.awareness = awareness
        self._close_lock = threading.Lock()
        self._closed = False

    def start_looking_at_user(self):
        self.awareness.setEngagementMode("FullyEngaged")
        self.awareness.setTrackingMode("Head")
        self.awareness.startAwareness()

    def stop_looking_at_user(self):
        self.awareness.stopAwareness()

    def close(self, connected=True):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        if not connected:
            return
        try:
            self.stop_looking_at_user()
        except Exception:
            log.exception("Failed to stop Pepper awareness")
