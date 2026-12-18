
import os
import sys
import time

REPOSITORY_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir)
)
if REPOSITORY_ROOT not in sys.path:
    sys.path.insert(0, REPOSITORY_ROOT)

from pepper.controller import PepperController

PEPPER_IP = os.environ.get("PEPPER_IP", "192.168.1.122")
PEPPER_PORT = int(os.environ.get("PEPPER_PORT", "9559"))

pepper = PepperController(PEPPER_IP, port=PEPPER_PORT)

# pepper.test_animation_list()
try:
    pepper.execute_animation("macarena")
    while pepper.activities.active_name() == "animation":
        time.sleep(0.1)
finally:
    pepper.close()
