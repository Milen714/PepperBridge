import os
import sys

REPOSITORY_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir)
)
if REPOSITORY_ROOT not in sys.path:
    sys.path.insert(0, REPOSITORY_ROOT)

from clients.pi_audio import PiAudioClient
from pepper.controller import PepperController

pepper_ip = os.environ.get("PEPPER_IP", "192.168.1.122")
pepper_port = int(os.environ.get("PEPPER_PORT", "9559"))
presence_source = os.environ.get("PRESENCE_SOURCE", "pepper")
radar_client = None
if presence_source == "ld2410":
    radar_client = PiAudioClient(
        os.environ.get("AUDIO_HOST", "pi-audio"),
        int(os.environ.get("AUDIO_PORT", "50005")),
        presence_port=int(os.environ.get("PRESENCE_PORT", "50006")),
    )
pepper = PepperController(
    pepper_ip,
    pepper_port,
    presence_source=presence_source,
    radar_client=radar_client,
)
try:
    pepper.test_animation_list()
finally:
    pepper.close()
