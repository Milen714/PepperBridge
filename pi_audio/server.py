import json
import logging
import os
import re
import signal
import socket
import struct
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from presence_sensor import PresenceSensor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] pi-audio: %(message)s",
)
log = logging.getLogger("pi-audio")

BIND_HOST = os.environ.get("AUDIO_BIND_HOST", "0.0.0.0")
PORT = int(os.environ.get("AUDIO_PORT", "50005"))
STANDBY_PORT = int(os.environ.get("STANDBY_AUDIO_PORT", "50007"))
AUDIO_INPUT = os.environ.get("AUDIO_INPUT", "respeaker").strip().lower()
DEVICE_OVERRIDE = os.environ.get("AUDIO_DEVICE", "").strip()
SAMPLE_RATE = int(os.environ.get("SAMPLE_RATE", "16000"))
CHUNK_SAMPLES = int(os.environ.get("CHUNK_SAMPLES", "512"))

if AUDIO_INPUT in ("respeaker", "xvf3800", "l16k2ch"):
    MODE = "respeaker"
elif AUDIO_INPUT in ("webcam", "usb", "c270"):
    MODE = "webcam"
else:
    MODE = "i2s"

# XVF3800 2ch firmware: 0 = Conference (Left), 1 = ASR (Right)
RESPEAKER_CHANNEL = 1 if os.environ.get("RESPEAKER_CHANNEL", "1").strip() == "1" else 0

_raw_gain = os.environ.get("MIC_GAIN", "").strip()
MIC_GAIN = float(_raw_gain) if _raw_gain else (2.0 if MODE == "i2s" else 1.0)

_raw_skip = os.environ.get("SKIP_INITIAL_CHUNKS", "").strip()
SKIP_INITIAL_CHUNKS = int(_raw_skip) if _raw_skip else (3 if MODE == "i2s" else 0)
PRESENCE_PORT = int(os.environ.get("PRESENCE_PORT", "50006"))


class CaptureCoordinator:
    """Own single-client ALSA capture with priority preemption for active chat."""

    def __init__(self):
        self._capture_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._priority_active = threading.Event()
        self._standby_stop = None
        self._standby_conn = None
        self._standby_proc = None

    def preempt_standby(self):
        """Immediately stop any running standby capture so active chat takes over."""
        with self._state_lock:
            stop_event = self._standby_stop
            conn = self._standby_conn
            proc = self._standby_proc
        if stop_event is not None:
            stop_event.set()
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def acquire_priority(self):
        self._priority_active.set()
        self.preempt_standby()
        self._capture_lock.acquire()

    def release_priority(self):
        try:
            self._capture_lock.release()
        finally:
            self._priority_active.clear()

    def try_acquire_standby(self, conn):
        if self._priority_active.is_set():
            return None
        if not self._capture_lock.acquire(blocking=False):
            return None
        if self._priority_active.is_set():
            self._capture_lock.release()
            return None
        stop_event = threading.Event()
        with self._state_lock:
            self._standby_stop = stop_event
            self._standby_conn = conn
            self._standby_proc = None
        return stop_event

    def register_standby_proc(self, proc):
        with self._state_lock:
            self._standby_proc = proc

    def release_standby(self):
        with self._state_lock:
            self._standby_stop = None
            self._standby_conn = None
            self._standby_proc = None
        self._capture_lock.release()


class PresenceHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class PresenceHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sensor = None

    def do_GET(self):
        if self.path != "/presence":
            self.send_error(404)
            return
        payload = json.dumps(self.sensor.snapshot()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        log.debug("Presence API: " + fmt, *args)


_MODE_CONFIG = {
    "respeaker": ("S16_LE", 2, 4),
    "webcam": ("S16_LE", 1, 2),
    "i2s": ("S32_LE", 2, 8),
}
_device_lock = threading.Lock()
_cached_device = None


def detect_device():
    if DEVICE_OVERRIDE:
        return DEVICE_OVERRIDE

    if MODE == "respeaker":
        keywords = ("respeaker", "xvf3800", "l16k2ch")
        fallback = "plughw:3,0"
    elif MODE == "webcam":
        keywords = ("webcam", "c270", "usb audio", "usb")
        fallback = "plughw:3,0"
    else:
        keywords = ("adau7002", "googlevoi", "i2s")
        fallback = "plughw:2,0"

    try:
        output = subprocess.check_output(
            ["arecord", "-l"], stderr=subprocess.STDOUT, text=True
        )
        for line in output.splitlines():
            lower = line.lower()
            if any(k in lower for k in keywords):
                match = re.search(r"card\s+(\d+):", lower)
                if match:
                    return f"plughw:{match.group(1)},0"
    except Exception as exc:
        log.warning("arecord -l failed (%s); falling back to %s", exc, fallback)

    log.warning("No %s capture card matched; falling back to %s", MODE, fallback)
    return fallback


def get_device(refresh=False):
    global _cached_device
    with _device_lock:
        if refresh or _cached_device is None:
            _cached_device = detect_device()
        return _cached_device


def invalidate_device():
    global _cached_device
    with _device_lock:
        _cached_device = None


def read_exact(stream, num_bytes):
    chunks = []
    remaining = num_bytes
    while remaining > 0:
        data = stream.read(remaining)
        if not data:
            break
        chunks.append(data)
        remaining -= len(data)
    return b"".join(chunks)


def _make_chunk_transform(mode):
    pack_fmt = f"<{CHUNK_SAMPLES}h"
    if mode == "webcam":
        if MIC_GAIN == 1.0:
            return lambda raw: raw

        def _webcam(raw):
            samples = struct.unpack(pack_fmt, raw)
            scaled = [max(-32768, min(32767, int(s * MIC_GAIN))) for s in samples]
            return struct.pack(pack_fmt, *scaled)

        return _webcam

    if mode == "respeaker":
        unpack_fmt = f"<{CHUNK_SAMPLES * 2}h"

        def _respeaker(raw):
            samples = struct.unpack(unpack_fmt, raw)[RESPEAKER_CHANNEL::2]
            if MIC_GAIN != 1.0:
                samples = [max(-32768, min(32767, int(s * MIC_GAIN))) for s in samples]
            return struct.pack(pack_fmt, *samples)

        return _respeaker

    unpack_fmt = f"<{CHUNK_SAMPLES * 2}i"
    prev_raw = 0.0
    prev_filtered = 0.0

    def _i2s(raw):
        nonlocal prev_raw, prev_filtered
        pcm_samples = []
        for raw_val in struct.unpack(unpack_fmt, raw)[0::2]:
            sample = raw_val / 65536.0
            filtered = sample - prev_raw + 0.995 * prev_filtered
            prev_raw = sample
            prev_filtered = filtered
            amplified = int(filtered * MIC_GAIN)
            if amplified > 32767:
                amplified = 32767
            elif amplified < -32768:
                amplified = -32768
            pcm_samples.append(amplified)
        return struct.pack(pack_fmt, *pcm_samples)

    return _i2s


def _stream_pcm(proc, conn, raw_bytes_per_chunk, transform, stop_event=None):
    chunks_seen = 0
    while not (stop_event and stop_event.is_set()):
        raw_bytes = read_exact(proc.stdout, raw_bytes_per_chunk)
        if len(raw_bytes) < raw_bytes_per_chunk:
            rc = proc.poll()
            log.warning("arecord stream ended early (rc=%s)", rc)
            return False

        payload = transform(raw_bytes)
        chunks_seen += 1
        if chunks_seen <= SKIP_INITIAL_CHUNKS:
            continue
        conn.sendall(payload)
    return True


def stream_to_client(
    conn,
    addr,
    device,
    *,
    role="active",
    stop_event=None,
    on_proc_started=None,
):
    alsa_format, channels, frame_bytes = _MODE_CONFIG[MODE]
    bufsize = CHUNK_SAMPLES * frame_bytes
    cmd = [
        "arecord",
        "-D",
        device,
        "-f",
        alsa_format,
        "-r",
        str(SAMPLE_RATE),
        "-c",
        str(channels),
        "-t",
        "raw",
        "-q",
    ]

    log.info(
        "Client %s (%s) connected; starting %s capture on %s",
        addr,
        role,
        MODE,
        device,
    )
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn.settimeout(5.0)

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=bufsize)
    if on_proc_started is not None:
        on_proc_started(proc)

    arecord_ok = True
    try:
        arecord_ok = _stream_pcm(
            proc,
            conn,
            bufsize,
            _make_chunk_transform(MODE),
            stop_event=stop_event,
        )
    except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError) as exc:
        log.info("Client %s (%s) disconnected (%s)", addr, role, exc)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        try:
            conn.close()
        except OSError:
            pass
        log.info("Capture stopped for %s (%s)", addr, role)
    return arecord_ok


def _serve_standby(standby_srv, coordinator, shutdown_event):
    standby_srv.settimeout(0.5)
    while not shutdown_event.is_set():
        try:
            conn, addr = standby_srv.accept()
        except socket.timeout:
            continue
        except OSError as exc:
            if shutdown_event.is_set():
                break
            log.warning("Standby audio accept error: %s", exc)
            continue

        stop_event = coordinator.try_acquire_standby(conn)
        if stop_event is None:
            log.info("Rejecting standby client %s while active capture owns mic", addr)
            try:
                conn.close()
            except OSError:
                pass
            continue

        try:
            active_device = get_device()
            ok = stream_to_client(
                conn,
                addr,
                active_device,
                role="standby",
                stop_event=stop_event,
                on_proc_started=coordinator.register_standby_proc,
            )
            if not ok and not stop_event.is_set():
                invalidate_device()
        finally:
            coordinator.release_standby()


def main():
    device = get_device(refresh=True)
    log.info(
        "Listening on %s:%d (active) and %s:%d (standby) (mode=%s, device=%s, rate=%d Hz, gain=%.1f%s)",
        BIND_HOST,
        PORT,
        BIND_HOST,
        STANDBY_PORT,
        MODE,
        device,
        SAMPLE_RATE,
        MIC_GAIN,
        f", ch={RESPEAKER_CHANNEL}" if MODE == "respeaker" else "",
    )

    presence_sensor = PresenceSensor(
        port=os.environ.get("PRESENCE_SERIAL_PORT", "/dev/ttyAMA0"),
        max_distance_cm=int(os.environ.get("PRESENCE_MAX_DISTANCE_CM", "180")),
        hold_time_sec=float(os.environ.get("PRESENCE_HOLD_TIME_SEC", "2.0")),
        close_distance_cm=int(os.environ.get("PRESENCE_CLOSE_CM", "80")),
        near_distance_cm=int(os.environ.get("PRESENCE_NEAR_CM", "150")),
        far_distance_cm=int(os.environ.get("PRESENCE_FAR_CM", "220")),
    ).start()
    PresenceHandler.sensor = presence_sensor
    presence_server = PresenceHTTPServer((BIND_HOST, PRESENCE_PORT), PresenceHandler)
    presence_thread = threading.Thread(
        target=presence_server.serve_forever,
        name="presence-http",
        daemon=True,
    )
    presence_thread.start()
    log.info("LD2410 presence API listening on %s:%d", BIND_HOST, PRESENCE_PORT)

    coordinator = CaptureCoordinator()
    shutdown_event = threading.Event()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((BIND_HOST, PORT))
    srv.listen(1)
    srv.settimeout(0.5)

    standby_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    standby_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    standby_srv.bind((BIND_HOST, STANDBY_PORT))
    standby_srv.listen(1)

    standby_thread = threading.Thread(
        target=_serve_standby,
        args=(standby_srv, coordinator, shutdown_event),
        name="standby-audio",
        daemon=True,
    )
    standby_thread.start()

    def _handle_sigterm(signum, frame):
        shutdown_event.set()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _handle_sigterm)

    try:
        while not shutdown_event.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError as exc:
                if shutdown_event.is_set():
                    break
                log.warning("Active audio accept error: %s", exc)
                continue
            coordinator.acquire_priority()
            try:
                active_device = get_device()
                ok = stream_to_client(conn, addr, active_device, role="active")
                if not ok:
                    invalidate_device()
            finally:
                coordinator.release_priority()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        shutdown_event.set()
        coordinator.preempt_standby()
        for sock in (srv, standby_srv):
            try:
                sock.close()
            except OSError:
                pass
        presence_server.shutdown()
        presence_server.server_close()
        presence_sensor.stop()


if __name__ == "__main__":
    main()
