FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        fonts-dejavu-core \
        fonts-noto-core \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data
COPY supabase ./supabase

RUN mkdir -p /tmp/affiliate-bot \
    && useradd --create-home --uid 10001 bot \
    && chown -R bot:bot /app /tmp/affiliate-bot
USER bot

ENV FONT_PATH=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf \
    VIDEO_OUTPUT_DIR=/tmp/affiliate-bot

CMD ["python", "-m", "app.cli", "run-scheduler"]
