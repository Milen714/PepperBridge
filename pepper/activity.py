"""Serialize Pepper operations that use body motion or the loudspeakers."""
import threading


class ActivityCoordinator(object):
    """Allow one incompatible Pepper activity at a time.

    Animated speech may carry its own PCM buffer; that is one coordinated
    activity. Awareness, presence lookups, and LED state changes are independent.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._token = None
        self._name = None

    def acquire(self, name):
        with self._lock:
            if self._token is not None:
                raise RuntimeError(
                    "Cannot start %s while %s is active" % (name, self._name)
                )
            token = object()
            self._token = token
            self._name = name
            return token

    def release(self, token):
        if token is None:
            return False
        with self._lock:
            if token is not self._token:
                return False
            self._token = None
            self._name = None
            return True

    def active_name(self):
        with self._lock:
            return self._name
