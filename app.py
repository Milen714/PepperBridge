"""Application entry point for the Python 2.7 NAOqi bridge."""
import logging
import os
import signal

from bridge.server import PepperBridge

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("PepperBridge")


def interrupt(signum, frame):
    # Unwind the socket loop before taking the bridge's shutdown locks.
    raise SystemExit(0)


def main():
    bridge = PepperBridge(
        pepper_ip=os.environ.get("PEPPER_IP", "192.168.1.122"),
        host=os.environ.get("BRIDGE_HOST", "0.0.0.0"),
        port=int(os.environ.get("BRIDGE_PORT", "9999")),
        pepper_port=int(os.environ.get("PEPPER_PORT", "9559")),
        presence_source=os.environ.get("PRESENCE_SOURCE", "ld2410"),
        audio_host=os.environ.get("AUDIO_HOST", "pi-audio"),
        audio_port=int(os.environ.get("AUDIO_PORT", "50005")),
        presence_port=int(os.environ.get("PRESENCE_PORT", "50006")),
        auth_token=os.environ.get("PEPPER_BRIDGE_TOKEN", ""),
    )
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    try:
        bridge.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("Bridge shutting down")
        bridge.close()
    except Exception:
        log.exception("Bridge failed")
        bridge.close()


if __name__ == "__main__":
    main()
