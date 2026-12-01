# Pepper Python Bridge

The Pepper-facing bridge runs under Python 2.7 because the NAOqi Python SDK
uses Python 2.7. The supported SDK archive is NAOqi 2.8.7.4 for Linux x86_64.
The Docker image sets `PYTHONPATH`, `QI_SDK_PREFIX`, and
`LD_LIBRARY_PATH` for the extracted SDK.
Pepper services continue to use remote `ALProxy` connections, created once in
`PepperServices` and shared with the capabilities.

The SDK archive is not stored in Git. Download
`pynaoqi-python2.7-2.8.7.4-linux64-20210819_141148.tar.gz` from the
[SoftBank Robotics Developer Center](https://doc.aldebaran.com/2-8/dev/community_software.html#retrieving-software)
and place it in the repository root before building. The Docker build accepts
`NAOQI_SDK_ARCHIVE` if you use a compatible archive with a different filename.
Keep that SDK archive in the build context because the Dockerfile copies it
during image creation. Local environment files and caches stay out of the image.

## Project layout

```text
.
|-- app.py                         # Configures and starts the bridge
|-- pepper_bridge.py               # TCP server and command dispatcher
|-- bridge_protocol.py             # Shared J/P/F frame protocol
|-- esp32_client.py                # Separate ESP32 microphone and radar client
|-- pepper_controller.py           # Backwards-compatible controller import
|-- pepper/
|   |-- controller.py              # Pepper facade, proxy ownership, lifecycle
|   |-- services.py                # Central NAOqi ALProxy creation
|   `-- capabilities/
|       |-- audio.py               # Buffered and incremental PCM operations
|       |-- animation.py           # Gesture validation and execution
|       |-- speech.py              # Animated speech and raw PCM playback
|       |-- leds.py                # Face LEDs and ear animation lifecycle
|       |-- awareness.py           # User tracking lifecycle
|       `-- presence.py            # Pepper or ESP32 presence source
|-- pepper_animations.py           # Installed animation path catalog
|-- ear_led_animator.py            # Ear LED worker using the shared ALLeds proxy
|-- Dockerfile
|-- compose.yaml
`-- docker/
    |-- entrypoint.sh
    `-- extract_sdk.py
```

`bridgewithstream.py` is an older, inactive bridge implementation. The active
application is `app.py`, which starts `pepper_bridge.py`.

## Build and run

Copy `.env.example` to `.env` and set `PEPPER_IP` and `ESP32_IP`. Then run
from the repository root:

```sh
docker compose up --build
```

For a compatible SDK archive with a different filename, build the bridge with
`docker compose build --build-arg NAOQI_SDK_ARCHIVE=your-sdk.tar.gz pepper-bridge`
before starting Compose.

Compose starts the Pi audio service with its existing `/dev/snd` device access,
audio group, and server configuration. The bridge container uses the image
source at `/opt/pepper-bridge`; its repository mount includes the new package
structure. It starts after the one-shot `binfmt` service completes.

The NAOqi SDK image is Linux amd64. On ARM hosts, Compose runs the privileged
one-shot `tonistiigi/binfmt` service to register amd64 emulation before starting
the bridge. If you need to register it manually, use:

```sh
sudo docker run --privileged --rm tonistiigi/binfmt --install amd64
sudo docker run --rm --platform linux/amd64 debian:bookworm-slim /bin/echo amd64-ok
```

The bridge listens on `BRIDGE_HOST` and `BRIDGE_PORT` inside the container
(Compose binds it to `0.0.0.0:9999`). `BRIDGE_PORT` controls the published host
port. Pepper's NAOqi port is configurable with `PEPPER_PORT` (default 9559).
`ESP32_PORT`, `AUDIO_HOST`, and `AUDIO_PORT` configure microphone transport.
The Pi audio service keeps its existing port, input, and device settings.

Set `PEPPER_LEDS_ENABLED=false` for a virtual robot without LED hardware. Set
`PRESENCE_SOURCE=esp32` to use the radar's `inRange` response (default), or
`PRESENCE_SOURCE=pepper` to use Pepper's PeoplePerception values from
`ALMemory`. A failure to read the selected source returns an error response;
the bridge does not report a hard-coded presence value.

## Runtime behavior

The bridge keeps the existing TCP framing: `J` JSON commands/responses, `P`
PCM payloads, and `F` playback finish frames. The active `stream_audio`
command buffers up to 32 MiB before playing at 48 kHz stereo s16le; the
microphone reports 16 kHz mono s16le. No wire framing, command names, sample
formats, or size limits were changed.

Gesture execution runs as a NAOqi task with a monitor worker, so the TCP reader
can continue receiving commands. The bridge immediately returns the existing
success/action/animation
response with an additional `execution: started` field. It does not send a
second completion frame, which keeps the one-response-per-command behavior used
by current clients. While a gesture or streamed audio is active, conflicting
Pepper motion/audio requests are rejected. Completion and animation failures
are recorded in the bridge log.

On SIGINT, SIGTERM, or server shutdown, the bridge stops ESP32 audio workers,
closes the client and listener sockets, stops awareness and LED workers, resets
audio stream state, and asks Pepper to rest. A backend client disconnect only
stops that client's microphone stream and discards any unfinished buffered
playback; it does not close Pepper resources, so another client can connect.

Stop the Compose services with `docker compose down`.
