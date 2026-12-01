
import os
import sys
import time

REPOSITORY_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir)
)
if REPOSITORY_ROOT not in sys.path:
    sys.path.insert(0, REPOSITORY_ROOT)

from pepper.controller import PepperController
# PEPPER_IP = "172.28.111.16"
PEPPER_IP = "192.168.1.122"
# PEPPER_IP = "127.0.0.1"

pepper = PepperController(PEPPER_IP)

# pepper.open_tablet_webpage("http://192.168.1.246:5173/")
# pepper.test_animation_list()
try:
    pepper.execute_animation("macarena")
    while pepper.activities.active_name() == "animation":
        time.sleep(0.1)
finally:
    pepper.close()
