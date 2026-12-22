FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOCAL_WHISPER_DOWNLOAD_ROOT=/opt/whisper-models

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    poppler-utils \
    tesseract-ocr \
    tesseract-ocr-ara \
    tesseract-ocr-eng \
    antiword \
    postgresql-client \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bake the CPU speech-to-text model into the image so WhatsApp voice notes keep
# working even if the OpenAI transcription API is unavailable/out of credits.
RUN mkdir -p /opt/whisper-models && python - <<'PY'
from faster_whisper import WhisperModel
WhisperModel("small", device="cpu", compute_type="int8", download_root="/opt/whisper-models")
print("Local Whisper model cached")
PY

COPY . .

RUN mkdir -p /data/media /data/backups

EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
