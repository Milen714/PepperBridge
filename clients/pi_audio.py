"""Python 2 compatible client for the Pi audio and LD2410 services."""

import json
import logging
import socket
import threading

try:
    import urllib2
    from urllib2 import HTTPError, URLError
except ImportError:
    import urllib.request as urllib2
    from urllib.error import HTTPError, URLError

log = logging.getLogger(__name__)


class PiAudioClient(object):
    def __init__(self, host="pi-audio", audio_port=50005,
                 presence_port=50006, timeout=5.0):
        self.host = host
        self.audio_port = int(audio_port)
        self.presence_port = int(presence_port)
        self.timeout = float(timeout)
        self._stop = threading.Event()
        self._thread = None
        self._socket = None

    def person_present(self):
        url = "http://%s:%d/presence" % (self.host, self.presence_port)
        try:
            response = urllib2.urlopen(url, timeout=self.timeout)
            try:
                payload = response.read()
            finally:
                response.close()
        except (HTTPError, URLError, socket.error) as exc:
            raise IOError("Could not read Pi LD2410 presence: %s" % exc)
        if not isinstance(payload, str):
            payload = payload.decode("utf-8")
        try:
            status = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid Pi presence response: %s" % exc)
        if not isinstance(status, dict) or not status.get("available"):
            raise IOError("Pi LD2410 sensor is unavailable")
        return bool(status.get("present"))

    def start_microphone_recording(self, on_audio, on_end):
        if self._thread and self._thread.is_alive():
            if not self._stop.is_set():
                raise RuntimeError("Microphone already streaming")
            self._thread.join(3.0)
            if self._thread.is_alive():
                raise RuntimeError("Previous microphone stream is still stopping")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(on_audio, on_end))
        self._thread.daemon = True
        self._thread.start()

    def _run(self, on_audio, on_end):
        error = None
        try:
            sock = socket.create_connection((self.host, self.audio_port), self.timeout)
            self._socket = sock
            sock.settimeout(1.0)
            while not self._stop.is_set():
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    if not self._stop.is_set():
                        raise IOError("Pi audio stream disconnected")
                    break
                on_audio(data)
        except Exception as exc:
            if not self._stop.is_set():
                error = str(exc)
                log.exception("Pi audio stream failed")
        finally:
            self._close_socket()
            on_end(error)

    def _close_socket(self):
        sock = self._socket
        self._socket = None
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except socket.error:
                pass
            sock.close()

    def stop_microphone_recording(self):
        self._stop.set()
        self._close_socket()

    def stop(self):
        self.stop_microphone_recording()
        if self._thread and self._thread != threading.current_thread():
            self._thread.join(3.0)
