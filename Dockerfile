FROM python:3.12-slim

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

CMD ["python", "-m", "backend.main", \
     "--host", "0.0.0.0", \
     "--config", "/app/config/config.yml", \
     "--db", "/app/data/koguma.db"]
