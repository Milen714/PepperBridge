FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir \
    cactus-compute \
    onnxruntime \
    numpy \
    websockets

RUN mkdir -p /app/models && \
    curl -fsSL https://raw.githubusercontent.com/snakers4/silero-vad/master/src/silero_vad/data/silero_vad.onnx \
    -o /app/models/silero_vad.onnx

WORKDIR /app
COPY . /app/pi_kiosk

ENV SILERO_VAD_MODEL_PATH=/app/models/silero_vad.onnx
ENV KIOSK_STT_LANGUAGE=en

CMD ["python3", "-u", "-m", "pi_kiosk.main"]
