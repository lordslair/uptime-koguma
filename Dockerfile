FROM python:3.13-alpine3.25

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ backend/
COPY frontend/ frontend/

# data/ and config.yml are provided at runtime (volume + read-only mount)
RUN mkdir -p data config

EXPOSE 8000

# the container CMD listens on 8000 (the default --port)
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1

CMD ["python", "-m", "backend.main", \
     "--host", "0.0.0.0", \
     "--config", "/app/config/config.yml", \
     "--db", "/app/data/koguma.db"]
