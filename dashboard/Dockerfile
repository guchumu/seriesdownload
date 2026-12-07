FROM python:3.12-slim

ARG BENTO4_VERSION=1-6-0-641

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl unzip \
 && curl -fsSL -o /tmp/bento.zip \
      "https://www.bok.net/Bento4/binaries/Bento4-SDK-${BENTO4_VERSION}.x86_64-unknown-linux.zip" \
 && unzip -j /tmp/bento.zip "*/bin/mp4decrypt" -d /usr/local/bin \
 && chmod +x /usr/local/bin/mp4decrypt \
 && rm -f /tmp/bento.zip \
 && apt-get purge -y curl unzip \
 && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && (python -m playwright install --with-deps chromium || echo 'AVISO: sin Chromium')

COPY app ./app
COPY config ./config
COPY tools/drm_doctor.py ./tools/drm_doctor.py

ENV DATA_DIR=/data \
    PYTHONUNBUFFERED=1

EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
