"""Own one NAOqi session and its service proxies."""
import logging
import os
import threading
import time
import weakref

log = logging.getLogger(__name__)

SERVICE_NAMES = {
    "motion": "ALMotion",
    "posture": "ALRobotPosture",
    "tts": "ALTextToSpeech",
    "animated_speech": "ALAnimatedSpeech",
    "speaking_movement": "ALSpeakingMovement",
    "awareness": "ALBasicAwareness",
    "tablet": "ALTabletService",
    "audio": "ALAudioDevice",
    "memory": "ALMemory",
    "animation_player": "ALAnimationPlayer",
    "behavior_manager": "ALBehaviorManager",
    "leds": "ALLeds",
}


def env_enabled(name, default=True):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "no", "off")


class PepperConnectionError(RuntimeError):
    """A Pepper command could not reach its NAOqi service."""


def is_connection_error(error):
    if isinstance(error, PepperConnectionError):
        return True
    message = str(error).lower()
    if any(line.strip() == "disconnected" for line in message.splitlines()):
        return True
    return any(marker in message for marker in (
        "module destroyed",
        "socket disconnected",
        "socket is disconnected",
        "session disconnected",
        "session is disconnected",
        "session is not connected",
        "not connected to a service directory",
        "connection closed",
        "connection lost",
        "connection refused",
        "connection reset",
        "connection timed out",
        "broken pipe",
        "network is unreachable",
        "no route to host",
    ))


def _wait_for_result(future, timeout_ms):
    try:
        return future.value(timeout_ms)
    except Exception:
        future.cancel()
        raise


class _ServiceProxy(object):
    """Report transport failures from both commands and capability workers."""

    def __init__(self, service, owner):
        self._service = service
        self._owner = owner

    def __getattr__(self, method):
        remote_call = getattr(self._service, method)

        def call(*args, **kwargs):
            timeout_ms = self._owner._call_timeout_ms()
            try:
                if timeout_ms is not None and not kwargs.get("_async", False):
                    kwargs["_async"] = True
                    return _wait_for_result(remote_call(*args, **kwargs), timeout_ms)
                return remote_call(*args, **kwargs)
            except Exception as exc:
                if is_connection_error(exc):
                    self._owner._mark_lost(str(exc))
                    raise PepperConnectionError(str(exc))
                raise

        return call


class PepperServices(object):
    """Open a fresh SDK session every time the bridge connects to Pepper."""

    CONNECT_TIMEOUT_SECONDS = 5.0
    SHUTDOWN_TIMEOUT_SECONDS = 2.5
    RPC_TIMEOUT_MS = 2000

    REQUIRED = (
        "motion", "posture", "tts", "animated_speech", "speaking_movement",
        "awareness", "memory", "animation_player",
    )

    def __init__(self, ip, port=9559, leds_enabled=None, on_connection_lost=None):
        import qi

        self.ip = ip
        self.port = int(port)
        self.leds_enabled = (
            env_enabled("PEPPER_LEDS_ENABLED", True)
            if leds_enabled is None else bool(leds_enabled)
        )
        self._lock = threading.Lock()
        self._closed = False
        self._lost_reason = None
        self._shutdown_deadline = None
        self._on_connection_lost = on_connection_lost
        self._session = qi.Session()
        self.proxies = {}
        host = "[%s]" % ip if ":" in ip and not ip.startswith("[") else ip
        deadline = time.time() + self.CONNECT_TIMEOUT_SECONDS
        owner_ref = weakref.ref(self)

        def disconnected(reason):
            owner = owner_ref()
            if owner is not None:
                owner._mark_lost("NAOqi session disconnected: %s" % reason)

        try:
            self._session.disconnected.connect(disconnected)
            _wait_for_result(
                self._session.connect("tcp://%s:%s" % (host, self.port), _async=True),
                self._remaining_ms(deadline),
            )
            for key in self.REQUIRED:
                self._connect(key, deadline, required=True)
            optional = ("tablet", "behavior_manager")
            if self.leds_enabled:
                optional += ("leds", "audio")
            for key in optional:
                self._connect(key, deadline, required=False)
            self._call_timeout_ms()
        except Exception:
            self.close()
            raise

    @staticmethod
    def _remaining_ms(deadline):
        remaining = int((deadline - time.time()) * 1000)
        if remaining <= 0:
            raise PepperConnectionError("Timed out initializing Pepper services")
        return remaining

    def _connect(self, key, deadline, required):
        service_name = SERVICE_NAMES[key]
        try:
            timeout_ms = self._remaining_ms(deadline)
            service = _wait_for_result(
                self._session.service(service_name, _async=True), timeout_ms
            )
        except Exception as exc:
            if required:
                raise PepperConnectionError(
                    "Could not initialize required NAOqi service %s: %s" %
                    (service_name, exc)
                )
            log.warning("Optional NAOqi service %s unavailable: %s", service_name, exc)
            return
        self.proxies[key] = _ServiceProxy(service, self)

    def get(self, key):
        return self.proxies.get(key)

    def _call_timeout_ms(self):
        with self._lock:
            if self._closed or self._lost_reason is not None:
                raise PepperConnectionError(self._lost_reason or "Pepper session closed")
            deadline = self._shutdown_deadline
        if deadline is not None:
            remaining = int((deadline - time.time()) * 1000)
            if remaining <= 0:
                raise RuntimeError("Timed out cleaning up Pepper on shutdown")
            return remaining

    def _mark_lost(self, reason):
        with self._lock:
            if self._closed or self._lost_reason is not None:
                return
            self._lost_reason = reason
            callback = self._on_connection_lost
        if callback is not None:
            try:
                callback(reason)
            except Exception:
                log.exception("Pepper connection loss callback failed")

    def check_connection(self):
        try:
            self._call_timeout_ms()
            if not self._session.isConnected():
                raise PepperConnectionError("NAOqi session disconnected")
            ping = self.get("motion").ping(_async=True)
            if not _wait_for_result(ping, self.RPC_TIMEOUT_MS):
                raise PepperConnectionError("ALMotion ping returned false")
            self._call_timeout_ms()
        except Exception as exc:
            reason = "Pepper health check failed: %s" % exc
            self._mark_lost(reason)
            raise PepperConnectionError(reason)

    def begin_shutdown(self):
        with self._lock:
            self._on_connection_lost = None
            self._shutdown_deadline = time.time() + self.SHUTDOWN_TIMEOUT_SECONDS

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._on_connection_lost = None
            self.proxies.clear()
        try:
            _wait_for_result(self._session.close(_async=True), self.RPC_TIMEOUT_MS)
        except Exception as exc:
            log.warning("Could not close the NAOqi session: %s", exc)
