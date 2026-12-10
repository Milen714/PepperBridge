"""Serialize Pepper operations that use body motion or the loudspeakers."""
import threading
import time


class ActivityCoordinator(object):
    """Allow one incompatible Pepper activity at a time.

    Animated speech may carry its own PCM buffer; that is one coordinated
    activity. Awareness, presence lookups, and LED state changes are independent.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._available = threading.Event()
        self._available.set()
        self._token = None
        self._name = None
        self._closed = False

    def acquire(self, name):
        with self._lock:
            if self._closed:
                raise RuntimeError("Pepper activity coordinator is closed")
            if self._token is not None:
                raise RuntimeError(
                    "Cannot start %s while %s is active" % (name, self._name)
                )
            token = object()
            self._token = token
            self._name = name
            self._available.clear()
            return token

    def release(self, token):
        if token is None:
            return False
        with self._lock:
            if token is not self._token:
                return False
            self._token = None
            self._name = None
            self._available.set()
            return True

    def active_name(self):
        with self._lock:
            return self._name

    def wait_until_idle(self, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        while True:
            with self._lock:
                if self._closed:
                    return False
                if self._token is None:
                    return True
            if deadline is None:
                self._available.wait()
            else:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._available.wait(remaining)

    def close(self):
        with self._lock:
            self._closed = True
            self._token = None
            self._name = None
            self._available.set()
