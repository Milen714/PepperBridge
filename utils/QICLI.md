# Choregraphe `qicli` quick reference

Replace `<PEPPER_IP>` with the robot's IP address on your network.

```bat
cd "C:\Program Files (x86)\Softbank Robotics\Choregraphe Suite 2.8\bin"

.\qicli.exe --qi-url=tcp://<PEPPER_IP>:9559 call ALAutonomousLife.setState "solitary"
.\qicli.exe --qi-url=tcp://<PEPPER_IP>:9559 call ALAutonomousLife.getState
.\qicli.exe --qi-url=tcp://<PEPPER_IP>:9559 call ALAutonomousLife.getActivityContextPermissionViolations "boot-config/."
.\qicli.exe --qi-url=tcp://<PEPPER_IP>:9559 call ALAutonomousLife.switchFocus "boot-config/."
```

Running a local Python 2.7 script with the Windows NAOqi SDK:

```bat
set PYTHONPATH=C:\PepperSDK\pynaoqi-python2.7-2.8.7.4-win64-vs2015-20210818_210634\lib
dir "%PYTHONPATH%\naoqi.py"
C:\Python27\python.exe utils\run_pepper.py
```
