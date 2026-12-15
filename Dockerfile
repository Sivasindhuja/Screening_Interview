FROM python:3.11-slim

WORKDIR /app

# System deps (audio/webrtc basics)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ffmpeg \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

COPY server/requirement.txt /app/server/requirement.txt
RUN pip install --no-cache-dir -r /app/server/requirement.txt

COPY server /app/server
COPY client /app/client

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/server
ENV HOST=0.0.0.0
ENV PORT=7860

WORKDIR /app/server

# Single service: serves WebRTC (/api/offer) + REST API + client UI.
CMD ["sh", "-c", "python bot.py --host 0.0.0.0 --port ${PORT:-7860} --transport webrtc"]