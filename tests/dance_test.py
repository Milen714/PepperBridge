


import os

from pepper.controller import PepperController
from clients.pi_audio import PiAudioClient

pepper_ip = os.environ.get("PEPPER_IP", "192.168.1.122")
pepper_port = int(os.environ.get("PEPPER_PORT", "9559"))
presence_source = os.environ.get("PRESENCE_SOURCE", "pepper")
radar_client = None
if presence_source in ("ld2410", "esp32"):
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

pepper.test_animation_list()
