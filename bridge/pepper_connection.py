"""Manage the lifetime of the bridge's current NAOqi controller."""
import logging
import threading
import time

log = logging.getLogger(__name__)


class PepperConnection(object):
    RETRY_INTERVAL = 10.0
    HEALTH_INTERVAL = 2.0

    def __init__(self, connect):
        self._connect = connect
        self._changed = threading.Condition()
        self._stop = threading.Event()
        self._attempt = None
        self._controller = None
        self._failure = None
        self._last_error = None
        self._worker = None

    @property
    def controller(self):
        with self._changed:
            if self._failure is None and not self._stop.is_set():
                return self._controller
            return None

    def health_status(self):
        with self._changed:
            if (
                self._controller is not None
                and self._failure is None
                and not self._stop.is_set()
            ):
                return True, None
            reason = self._failure or self._last_error or "Pepper is unavailable"
            return False, reason

    def start(self):
        with self._changed:
            if self._worker is not None or self._stop.is_set():
                return
            self._worker = threading.Thread(target=self._run, name="pepper-connection")
            self._worker.daemon = True
            self._worker.start()

    def invalidate(self, controller, reason):
        with self._changed:
            if self._controller is not controller:
                return
            attempt = self._attempt
        self._mark_lost(attempt, reason)

    def _mark_lost(self, attempt, reason):
        with self._changed:
            if attempt is self._attempt and self._failure is None:
                self._failure = reason or "NAOqi session disconnected"
                self._last_error = self._failure
                self._changed.notify_all()

    def _monitor(self, controller):
        while True:
            with self._changed:
                if self._failure is not None or self._stop.is_set():
                    return
                self._changed.wait(self.HEALTH_INTERVAL)
                if self._failure is not None or self._stop.is_set():
                    return
            controller.check_connection()

    def _run(self):
        while not self._stop.is_set():
            attempt = object()
            with self._changed:
                if self._stop.is_set():
                    return
                self._attempt = attempt
                self._failure = None
            controller = None
            published = False
            try:
                # Bind the token to the callback for this controller's lifetime.
                def connection_lost(reason, attempt_token=attempt):
                    self._mark_lost(attempt_token, reason)

                controller = self._connect(on_connection_lost=connection_lost)
                if not self._stop.is_set():
                    controller.check_connection()
                with self._changed:
                    if self._failure is None and not self._stop.is_set():
                        self._controller = controller
                        self._last_error = None
                        published = True
                        log.info("Pepper connected")
                self._monitor(controller)
            except Exception as exc:
                self._mark_lost(attempt, str(exc))
            finally:
                retry_at = time.time() + self.RETRY_INTERVAL
                with self._changed:
                    failure = self._failure
                    self._attempt = None
                    self._controller = None
                if failure is not None and not self._stop.is_set():
                    log.warning(
                        "Pepper unavailable (%s). Retrying in %g seconds",
                        failure, self.RETRY_INTERVAL,
                    )
                if controller is not None:
                    try:
                        if failure is None and published:
                            controller.close()
                        else:
                            controller.abort_connection()
                    except Exception:
                        log.exception("Failed to dispose of the Pepper controller")
            if self._stop.wait(max(0.0, retry_at - time.time())):
                return

    def request_stop(self):
        with self._changed:
            self._stop.set()
            self._changed.notify_all()

    def close(self):
        self.request_stop()
        with self._changed:
            worker = self._worker
        if worker is not None:
            worker.join(8.0)
            if worker.is_alive():
                log.warning("Pepper connection worker is still shutting down")
