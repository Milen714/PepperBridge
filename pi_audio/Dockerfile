FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    alsa-utils \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir aio-ld2410==1.1.0

WORKDIR /app
COPY server.py presence_sensor.py /app/

EXPOSE 50005
EXPOSE 50006
EXPOSE 50007
CMD ["python3", "-u", "/app/server.py"]
