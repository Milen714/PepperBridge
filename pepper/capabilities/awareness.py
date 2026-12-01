import logging

log = logging.getLogger(__name__)


class AwarenessCapability(object):
    def __init__(self, awareness):
        self.awareness = awareness

    def start_looking_at_user(self):
        self.awareness.setEngagementMode("FullyEngaged")
        self.awareness.setTrackingMode("Head")
        self.awareness.startAwareness()

    def stop_looking_at_user(self):
        self.awareness.stopAwareness()

    def close(self):
        try:
            self.stop_looking_at_user()
        except Exception:
            log.exception("Failed to stop Pepper awareness")
