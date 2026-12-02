


import os

from pepper.controller import PepperController

pepper_ip = os.environ.get("PEPPER_IP", "192.168.1.122")
pepper_port = int(os.environ.get("PEPPER_PORT", "9559"))
presence_source = os.environ.get("PRESENCE_SOURCE", "esp32")
pepper = PepperController(
            pepper_ip, pepper_port,
            radar_client=None)

pepper.test_animation_list()