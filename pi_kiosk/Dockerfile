FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir \
    cactus-compute==4.3.1 \
    onnxruntime==1.32.0 \
    numpy==2.5.5 \
    websockets==17.4

ARG SILERO_VAD_TAG=v5.1.2
ARG SILERO_VAD_SHA256=2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f
RUN mkdir -p /app/models && \
    curl -fsSL "https://raw.githubusercontent.com/snakers4/silero-vad/${SILERO_VAD_TAG}/src/silero_vad/data/silero_vad.onnx" \
    -o /app/models/silero_vad.onnx && \
    echo "${SILERO_VAD_SHA256}  /app/models/silero_vad.onnx" | sha256sum -c -

WORKDIR /app
COPY . /app/pi_kiosk

ENV SILERO_VAD_MODEL_PATH=/app/models/silero_vad.onnx
ENV KIOSK_STT_LANGUAGE=en

CMD ["python3", "-u", "-m", "pi_kiosk.main"]
