FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    QFW_CACHE_DIR=/app/.cache

RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt gunicorn>=22.0

COPY app.py ./
COPY quran_workbench ./quran_workbench
COPY static ./static
COPY scripts ./scripts

RUN mkdir -p /app/.cache

EXPOSE 5177

CMD ["gunicorn", "--bind", "0.0.0.0:5177", "--workers", "1", "--threads", "8", "--timeout", "120", "app:create_app()"]
