# Pepper Python Bridge

The Pepper bridge runs under Python 2.7 because the NAOqi Python SDK uses
Python 2.7. The supported SDK archive is NAOqi 2.8.7.4 for Linux amd64. Docker
sets `PYTHONPATH`, `QI_SDK_PREFIX`, and `LD_LIBRARY_PATH` for the extracted
SDK. `PepperServices` opens a NAOqi session and shares its service proxies
with the robot capabilities.

The SDK archive is not stored in Git. Download
`pynaoqi-python2.7-2.8.7.4-linux64-20210819_141148.tar.gz` from the
[SoftBank Robotics Developer Center](https://doc.aldebaran.com/2-8/dev/community_software.html#retrieving-software)
and place it in the repository root before building. The Dockerfile accepts a
compatible alternate filename with `NAOQI_SDK_ARCHIVE`; that archive must be
present in the build context. Build with an alternate archive filename using:

```sh
docker compose build --build-arg NAOQI_SDK_ARCHIVE=your-sdk.tar.gz pepper-bridge
docker compose up
```

## Project layout

```text
.
|-- app.py
|-- bridge/
|   |-- __init__.py
|   |-- server.py                 # TCP server and command dispatcher
|   `-- protocol.py               # Shared J/P/F wire framing
|-- clients/
|   |-- __init__.py
|   `-- esp32.py                  # ESP32 microphone and radar client
|-- pepper/
|   |-- __init__.py
|   |-- activity.py               # Shared motion/audio activity coordinator
|   |-- controller.py             # Pepper facade and lifecycle
|   |-- services.py               # Central ALProxy creation
|   `-- capabilities/
|       |-- __init__.py
|       |-- audio.py
|       |-- animation.py
|       |-- speech.py
|       |-- leds.py
|       |-- ear_led_animator.py
|       |-- awareness.py
|       `-- presence.py
|-- assets/
|   |-- __init__.py
|   `-- pepper_animations.py       # Installed behavior paths
|-- experiments/
|   |-- explore.py
|   |-- localize.py
|   `-- relocalize.py
|-- utils/
|   |-- run_pepper.py               # Manual robot script
|   |-- PepperServiceMenu.bat
|   |-- micTest.bat
|   `-- QICLI.md
|-- pi_audio/
|   |-- Dockerfile
|   `-- server.py
|-- docker/
|   |-- entrypoint.sh
|   `-- extract_sdk.py
|-- Dockerfile
|-- compose.yaml
|-- compose.dev.yaml
|-- .dockerignore
|-- .gitignore
|-- .env.example
`-- README.md
```

The active server is `bridge.server.PepperBridge`, started by `app.py`.
`bridge.protocol` stays compatible with Python 2.7 and Python 3 so it can be
shared with the backend. The localization and map exploration scripts in
`experiments/` are separate robot experiments and are not included in the
bridge image. The diagnostic scripts under `utils/` are also excluded from
the runtime image.

## Build and run

Copy `.env.example` to `.env`, set `PEPPER_IP`, then run:

```sh
docker compose up --build
```

The normal Compose configuration runs the source copied into the image and does
not mask it with a repository mount. For development with live source files,
use the optional override:

```sh
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

The Python 3.11 Pi audio service retains its `/dev/snd` device access, audio
group, `pi_audio/server.py` mount, restart policy, audio port, sample rate,
and chunk size. It also reads the LD2410 over the configured serial device and
serves presence status to the bridge on `PRESENCE_PORT` (default 50006).
Compose maps `PRESENCE_DEVICE` (default `/dev/ttyAMA0`) into the container.
`PRESENCE_MAX_DISTANCE_CM` and `PRESENCE_HOLD_TIME_SEC` tune detection range
and the short hold period used to avoid presence flicker.
To align defaults, `AUDIO_INPUT` now falls back to `webcam`, matching the
checked-in example; set it to `i2s` for the INMP441 input. `AUDIO_DEVICE` and
`MIC_GAIN` remain configurable through `.env`.

The bundled NAOqi SDK is Linux amd64. On ARM hosts, Compose runs the privileged
one-shot `binfmt` service before starting the bridge. To register amd64
emulation manually:

```sh
sudo docker run --privileged --rm tonistiigi/binfmt --install amd64
sudo docker run --rm --platform linux/amd64 debian:bookworm-slim /bin/echo amd64-ok
```

The bridge binds to `BRIDGE_HOST` and `BRIDGE_PORT` (defaults
`0.0.0.0:9999`). Compose publishes the same configured port. Pepper address and
port use `PEPPER_IP` and `PEPPER_PORT`. The bridge connects to the Pi audio and
presence service through `AUDIO_HOST`, `AUDIO_PORT`, and `PRESENCE_PORT`. Set
`PEPPER_LEDS_ENABLED=false` for a virtual robot without LED hardware.

`PRESENCE_SOURCE` must be `ld2410` or `pepper`. The default `ld2410` reads the
Pi-attached sensor; `pepper` uses PeoplePerception values from `ALMemory`.
Startup rejects any other value, and sensor errors are returned as command
errors rather than reported as absence.

Stop the services with `docker compose down`.

## Pepper activity and protocol

The bridge keeps the existing `J` JSON, `P` PCM, and `F` finish frames,
command names, formats, and frame limits. PCM playback remains 48 kHz stereo
s16le with the existing 32 MiB buffering limit; microphone audio remains
16 kHz mono s16le. Gesture commands receive one response when the NAOqi task
starts. The existing `execution: started` field distinguishes that response;
task completion, cancellation, and errors are recorded in logs without adding
an unsolicited completion frame.

The bridge accepts backend connections before connecting to Pepper and retries
every 10 seconds while Pepper is unavailable. Pi microphone recording and
LD2410 presence continue during an outage. A command that needs Pepper receives
a JSON reply with `status: warning` and `code: pepper_unavailable`. The backend
can keep its socket open and use it after Pepper reconnects. An interrupted
playback request ends with the warning.

Speech (including its optional PCM buffer), standalone buffered playback,
incremental PCM playback, and gestures use one activity coordinator. Only one
such activity may run at a time; speech and its paired PCM buffer are allowed
to run together as one operation, preserving the existing behavior. Awareness,
presence lookup, and LED updates may run independently. The bridge reader stays
available while gestures and speech tasks run. Animation variants advance only
after the NAOqi task completes successfully.

SIGINT, SIGTERM, and server shutdown stop active NAOqi tasks where available,
stop awareness and worker threads, close sockets, release audio state, stop LED
workers, and rest Pepper. Disconnecting a backend client stops its microphone
stream and discards unfinished buffered PCM without closing the reusable
Pepper controller.
